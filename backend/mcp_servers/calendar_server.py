"""
Google Calendar MCP server — exposes list_calendars, list_events, get_event, search_events.
Run standalone: python -m backend.mcp_servers.calendar_server
"""

import logging
import os

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

GOOGLE_CALENDAR_ACCESS_TOKEN = os.getenv("GOOGLE_CALENDAR_ACCESS_TOKEN", "")
CALENDAR_API_BASE = "https://www.googleapis.com/calendar/v3"

mcp = FastMCP("calendar")


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _configured() -> bool:
    return bool(GOOGLE_CALENDAR_ACCESS_TOKEN)


def _auth_header() -> dict[str, str]:
    return {"Authorization": f"Bearer {GOOGLE_CALENDAR_ACCESS_TOKEN}"}


def _fmt_event(event: dict) -> str:
    """Format a single calendar event as a human-readable string."""
    summary = event.get("summary", "(no title)")
    start_raw = event.get("start", {})
    end_raw = event.get("end", {})
    start = start_raw.get("dateTime") or start_raw.get("date", "")
    end = end_raw.get("dateTime") or end_raw.get("date", "")
    location = event.get("location", "")
    description = (event.get("description") or "").strip()[:300]
    organizer = event.get("organizer", {}).get("email", "")
    attendees = event.get("attendees", [])
    attendee_emails = ", ".join(a.get("email", "") for a in attendees[:8])
    status = event.get("status", "")
    event_id = event.get("id", "")

    parts = [
        f"Title:     {summary}",
        f"  Start:     {start}",
        f"  End:       {end}",
        f"  Status:    {status}",
        f"  Event ID:  {event_id}",
    ]
    if location:
        parts.append(f"  Location:  {location}")
    if organizer:
        parts.append(f"  Organizer: {organizer}")
    if attendee_emails:
        parts.append(f"  Attendees: {attendee_emails}")
    if description:
        parts.append(f"  Notes:     {description}")

    return "\n".join(parts)


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_calendars() -> str:
    """
    List all Google Calendars the user has access to.

    Returns the calendar ID, name, and access role for each calendar.
    Use the calendar ID with list_events or search_events to query a specific calendar.
    The primary calendar ID is usually 'primary'.
    """
    if not _configured():
        return "Error: GOOGLE_CALENDAR_ACCESS_TOKEN is not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{CALENDAR_API_BASE}/users/me/calendarList",
                headers=_auth_header(),
            )
            if resp.status_code == 401:
                return "Error: Google Calendar access denied — OAuth token may be expired."
            if resp.status_code == 403:
                return "Error: Google Calendar access forbidden — check OAuth scopes."
            resp.raise_for_status()

            calendars = resp.json().get("items", [])

    except httpx.HTTPStatusError as exc:
        logger.error("list_calendars HTTP error: %s", exc)
        return f"Error: Calendar API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("list_calendars request error: %s", exc)
        return f"Error: Could not reach Calendar API — {exc}."

    if not calendars:
        return "No calendars found."

    lines: list[str] = []
    for cal in calendars:
        cal_id = cal.get("id", "")
        name = cal.get("summary", "(unnamed)")
        role = cal.get("accessRole", "")
        primary = " [PRIMARY]" if cal.get("primary") else ""
        lines.append(f"• {name}{primary}  (id: {cal_id}, role: {role})")

    logger.debug("list_calendars returned %d calendars", len(lines))
    return f"Found {len(calendars)} calendar(s):\n\n" + "\n".join(lines)


@mcp.tool()
async def list_events(
    calendar_id: str = "primary",
    time_min: str = "",
    time_max: str = "",
    max_results: int = 20,
) -> str:
    """
    List upcoming events from a Google Calendar.

    Args:
        calendar_id:  Calendar ID to query (default: 'primary').
                      Use list_calendars() to find other calendar IDs.
        time_min:     Start of the time range in RFC3339 format, e.g. '2025-01-01T00:00:00Z'.
                      Defaults to the current time (returns future events only).
        time_max:     End of the time range in RFC3339 format.
                      Leave empty for no upper bound.
        max_results:  Maximum number of events to return (1–250, default 20).
    """
    if not _configured():
        return "Error: GOOGLE_CALENDAR_ACCESS_TOKEN is not configured."

    params: dict = {
        "orderBy": "startTime",
        "singleEvents": "true",
        "maxResults": min(max(1, max_results), 250),
    }
    if time_min:
        params["timeMin"] = time_min
    else:
        # Default to now so we only show future/current events
        import datetime as _dt
        params["timeMin"] = _dt.datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ")
    if time_max:
        params["timeMax"] = time_max

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events",
                headers=_auth_header(),
                params=params,
            )
            if resp.status_code == 401:
                return "Error: Google Calendar access denied — OAuth token may be expired."
            if resp.status_code == 403:
                return "Error: Google Calendar access forbidden — check OAuth scopes."
            if resp.status_code == 404:
                return f"Error: Calendar '{calendar_id}' not found."
            resp.raise_for_status()
            events = resp.json().get("items", [])

    except httpx.HTTPStatusError as exc:
        logger.error("list_events HTTP error: %s", exc)
        return f"Error: Calendar API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("list_events request error: %s", exc)
        return f"Error: Could not reach Calendar API — {exc}."

    if not events:
        return f"No upcoming events found in calendar '{calendar_id}'."

    formatted = "\n\n".join(_fmt_event(e) for e in events)
    logger.debug("list_events calendar=%s returned %d events", calendar_id, len(events))
    return f"Found {len(events)} event(s) in calendar '{calendar_id}':\n\n{formatted}"


@mcp.tool()
async def get_event(calendar_id: str, event_id: str) -> str:
    """
    Fetch the full details of a single Google Calendar event.

    Args:
        calendar_id:  Calendar ID that contains the event (use 'primary' for the main calendar).
        event_id:     The event ID returned by list_events or search_events.
    """
    if not _configured():
        return "Error: GOOGLE_CALENDAR_ACCESS_TOKEN is not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events/{event_id}",
                headers=_auth_header(),
            )
            if resp.status_code == 401:
                return "Error: Google Calendar access denied — OAuth token may be expired."
            if resp.status_code == 403:
                return "Error: Google Calendar access forbidden — check OAuth scopes."
            if resp.status_code == 404:
                return f"Error: Event '{event_id}' not found in calendar '{calendar_id}'."
            resp.raise_for_status()
            event = resp.json()

    except httpx.HTTPStatusError as exc:
        logger.error("get_event HTTP error: %s", exc)
        return f"Error: Calendar API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("get_event request error: %s", exc)
        return f"Error: Could not reach Calendar API — {exc}."

    logger.debug("get_event id=%s", event_id)
    return _fmt_event(event)


@mcp.tool()
async def search_events(query: str, calendar_id: str = "primary") -> str:
    """
    Search for Google Calendar events by free-text query.

    Searches event titles, descriptions, locations, and attendee names.

    Args:
        query:        Free-text search string (e.g. 'team standup', 'product review').
        calendar_id:  Calendar to search (default: 'primary').
                      Use list_calendars() to find other calendar IDs.
    """
    if not _configured():
        return "Error: GOOGLE_CALENDAR_ACCESS_TOKEN is not configured."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{CALENDAR_API_BASE}/calendars/{calendar_id}/events",
                headers=_auth_header(),
                params={
                    "q": query,
                    "maxResults": 20,
                    "singleEvents": "true",
                    "orderBy": "startTime",
                },
            )
            if resp.status_code == 401:
                return "Error: Google Calendar access denied — OAuth token may be expired."
            if resp.status_code == 403:
                return "Error: Google Calendar access forbidden — check OAuth scopes."
            if resp.status_code == 404:
                return f"Error: Calendar '{calendar_id}' not found."
            resp.raise_for_status()
            events = resp.json().get("items", [])

    except httpx.HTTPStatusError as exc:
        logger.error("search_events HTTP error: %s", exc)
        return f"Error: Calendar API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("search_events request error: %s", exc)
        return f"Error: Could not reach Calendar API — {exc}."

    if not events:
        return f"No events found for query '{query}' in calendar '{calendar_id}'."

    formatted = "\n\n".join(_fmt_event(e) for e in events)
    logger.debug("search_events query=%r calendar=%s returned %d events", query, calendar_id, len(events))
    return f"Found {len(events)} event(s) matching '{query}':\n\n{formatted}"


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
