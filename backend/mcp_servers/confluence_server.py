"""
Confluence MCP server — exposes search_confluence and get_confluence_page as MCP tools.
Run standalone: python -m backend.mcp_servers.confluence_server
"""

import logging
import os
from html.parser import HTMLParser
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

CONFLUENCE_BASE_URL = os.getenv("CONFLUENCE_BASE_URL", "").rstrip("/")
CONFLUENCE_EMAIL = os.getenv("CONFLUENCE_EMAIL", "")
CONFLUENCE_API_TOKEN = os.getenv("CONFLUENCE_API_TOKEN", "")

mcp = FastMCP("confluence")


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _configured() -> bool:
    return bool(CONFLUENCE_BASE_URL and CONFLUENCE_EMAIL and CONFLUENCE_API_TOKEN)


def _auth() -> httpx.BasicAuth:
    return httpx.BasicAuth(CONFLUENCE_EMAIL, CONFLUENCE_API_TOKEN)


def _api(path: str) -> str:
    """Build a full Confluence REST v1 API URL."""
    return f"{CONFLUENCE_BASE_URL}/rest/api{path}"


def _web_url(relative: str) -> str:
    return f"{CONFLUENCE_BASE_URL}{relative}"


class _HTMLToText(HTMLParser):
    """Minimal HTML → plain text converter for Confluence storage-format bodies."""

    BLOCK_TAGS = {
        "p", "div", "br", "hr",
        "h1", "h2", "h3", "h4", "h5", "h6",
        "li", "tr", "td", "th",
        "pre", "blockquote",
        "table", "ul", "ol",
    }
    HEADING_PREFIX = {"h1": "# ", "h2": "## ", "h3": "### ", "h4": "#### "}

    def __init__(self) -> None:
        super().__init__()
        self._lines: list[str] = []
        self._buf: list[str] = []
        self._list_depth = 0
        self._skip_tags = {"script", "style"}
        self._skipping = 0

    def handle_starttag(self, tag: str, attrs: list) -> None:
        if tag in self._skip_tags:
            self._skipping += 1
            return
        if tag in self.BLOCK_TAGS:
            self._flush()
        prefix = self.HEADING_PREFIX.get(tag, "")
        if prefix:
            self._buf.append(prefix)
        if tag in ("ul", "ol"):
            self._list_depth += 1
        if tag == "li":
            self._buf.append("  " * (self._list_depth - 1) + "• ")
        if tag == "br":
            self._flush()

    def handle_endtag(self, tag: str) -> None:
        if tag in self._skip_tags:
            self._skipping = max(0, self._skipping - 1)
            return
        if tag in self.BLOCK_TAGS:
            self._flush()
        if tag in ("ul", "ol"):
            self._list_depth = max(0, self._list_depth - 1)

    def handle_data(self, data: str) -> None:
        if self._skipping:
            return
        self._buf.append(data)

    def _flush(self) -> None:
        text = "".join(self._buf).strip()
        if text:
            self._lines.append(text)
        self._buf = []

    def get_text(self) -> str:
        self._flush()
        return "\n".join(self._lines)


def _html_to_text(html: str) -> str:
    parser = _HTMLToText()
    parser.feed(html)
    return parser.get_text()


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def search_confluence(query: str, space_key: str = "") -> str:
    """
    Search Confluence pages using CQL full-text search.

    Returns matching pages with their titles, IDs, space keys, and URLs.
    Use get_confluence_page(page_id) to retrieve the full content of any result.

    Args:
        query:     The text to search for across all page content and titles.
        space_key: Optional Confluence space key to restrict the search (e.g. "ENG").
                   Leave empty to search all spaces.
    """
    if not _configured():
        return "Error: CONFLUENCE_BASE_URL, CONFLUENCE_EMAIL, or CONFLUENCE_API_TOKEN not configured."

    cql = f'text ~ "{query}" AND type = "page"'
    if space_key:
        cql += f' AND space.key = "{space_key}"'

    results: list[str] = []
    start = 0
    limit = 20

    try:
        async with httpx.AsyncClient(auth=_auth(), timeout=30.0) as client:
            while True:
                params: dict[str, Any] = {
                    "cql": cql,
                    "limit": limit,
                    "start": start,
                    "expand": "space,version",
                }
                resp = await client.get(_api("/content/search"), params=params)

                if resp.status_code == 401:
                    return "Error: Confluence authentication failed — check CONFLUENCE_EMAIL and CONFLUENCE_API_TOKEN."
                if resp.status_code == 403:
                    return "Error: Confluence access denied — the token may lack search permissions."
                if resp.status_code == 429:
                    return "Error: Confluence rate limit exceeded — please retry shortly."
                resp.raise_for_status()

                payload = resp.json()

                for page in payload.get("results", []):
                    page_id = page.get("id", "")
                    title = page.get("title", "Untitled")
                    space_name = page.get("space", {}).get("name", "")
                    space_k = page.get("space", {}).get("key", "")
                    web_path = page.get("_links", {}).get("webui", "")
                    url = _web_url(web_path) if web_path else ""
                    version = page.get("version", {}).get("number", "")

                    results.append(
                        f"Title:   {title}\n"
                        f"  ID:      {page_id}\n"
                        f"  Space:   {space_name} ({space_k})\n"
                        f"  Version: {version}\n"
                        f"  URL:     {url}"
                    )
                    logger.debug("search_confluence found page id=%s title=%r", page_id, title)

                total = payload.get("totalSize", 0)
                start += len(payload.get("results", []))
                if start >= total or not payload.get("results"):
                    break

    except httpx.HTTPStatusError as exc:
        logger.error("search_confluence HTTP error: %s", exc)
        return f"Error: Confluence API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("search_confluence request error: %s", exc)
        return f"Error: Could not reach Confluence — {exc}."

    if not results:
        return f"No Confluence pages found matching '{query}'."

    return f"Found {len(results)} page(s) matching '{query}':\n\n" + "\n\n".join(results)


@mcp.tool()
async def get_confluence_page(page_id: str) -> str:
    """
    Fetch the full content of a Confluence page by its numeric ID and return it as plain text.

    Retrieves the page title, space, version, URL, and the full body content
    converted from Confluence storage-format HTML to readable plain text.

    Args:
        page_id: The numeric Confluence page ID (visible in the page URL as pageId=...).
    """
    if not _configured():
        return "Error: CONFLUENCE_BASE_URL, CONFLUENCE_EMAIL, or CONFLUENCE_API_TOKEN not configured."

    if not page_id.strip().isdigit():
        return f"Error: '{page_id}' does not look like a valid Confluence page ID (expected a numeric ID)."

    try:
        async with httpx.AsyncClient(auth=_auth(), timeout=30.0) as client:
            resp = await client.get(
                _api(f"/content/{page_id}"),
                params={"expand": "body.storage,space,version,ancestors"},
            )

            if resp.status_code == 401:
                return "Error: Confluence authentication failed — check CONFLUENCE_EMAIL and CONFLUENCE_API_TOKEN."
            if resp.status_code == 403:
                return "Error: Confluence access denied — you may not have permission to view this page."
            if resp.status_code == 404:
                return f"Error: Page '{page_id}' not found in Confluence."
            if resp.status_code == 429:
                return "Error: Confluence rate limit exceeded — please retry shortly."
            resp.raise_for_status()

            page = resp.json()

    except httpx.HTTPStatusError as exc:
        logger.error("get_confluence_page HTTP error: %s", exc)
        return f"Error: Confluence API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("get_confluence_page request error: %s", exc)
        return f"Error: Could not reach Confluence — {exc}."

    title = page.get("title", "Untitled")
    space_name = page.get("space", {}).get("name", "")
    space_key = page.get("space", {}).get("key", "")
    version = page.get("version", {}).get("number", "")
    web_path = page.get("_links", {}).get("webui", "")
    url = _web_url(web_path) if web_path else ""

    # Breadcrumb from ancestors
    ancestors = page.get("ancestors", [])
    breadcrumb = " > ".join(a.get("title", "") for a in ancestors) + f" > {title}" if ancestors else title

    html_body = page.get("body", {}).get("storage", {}).get("value", "")
    plain_text = _html_to_text(html_body) if html_body else "(Page has no text content.)"

    logger.debug("get_confluence_page id=%s title=%r chars=%d", page_id, title, len(plain_text))

    header = (
        f"# {title}\n"
        f"Space:     {space_name} ({space_key})\n"
        f"Version:   {version}\n"
        f"Path:      {breadcrumb}\n"
        f"URL:       {url}\n\n"
    )
    return header + plain_text


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
