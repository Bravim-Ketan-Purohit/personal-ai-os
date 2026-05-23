"""
Notion MCP server — exposes search_notion and get_notion_page as MCP tools.
Run standalone: python -m backend.mcp_servers.notion_server
"""

import logging
import os
from typing import Any

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

NOTION_TOKEN = os.getenv("NOTION_TOKEN", "")
NOTION_VERSION = os.getenv("NOTION_VERSION", "2022-06-28")
NOTION_API_BASE = "https://api.notion.com/v1"

mcp = FastMCP("notion")


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {NOTION_TOKEN}",
        "Notion-Version": NOTION_VERSION,
        "Content-Type": "application/json",
    }


def _rich_text_to_str(rich_text: list[dict]) -> str:
    """Concatenate plain_text fields from a Notion rich_text array."""
    return "".join(rt.get("plain_text", "") for rt in rich_text)


def _block_to_line(block: dict, indent: int, numbered_counter: int) -> tuple[str, int]:
    """
    Convert one Notion block to a single text line.

    Returns (line, updated_numbered_counter). Counter is incremented for
    numbered_list_item blocks and reset to 0 for any other block type.
    """
    prefix = "  " * indent
    btype = block.get("type", "")
    data = block.get(btype, {})

    if btype == "paragraph":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}{text}", 0

    if btype == "heading_1":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}# {text}", 0

    if btype == "heading_2":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}## {text}", 0

    if btype == "heading_3":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}### {text}", 0

    if btype == "bulleted_list_item":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}• {text}", 0

    if btype == "numbered_list_item":
        text = _rich_text_to_str(data.get("rich_text", []))
        numbered_counter += 1
        return f"{prefix}{numbered_counter}. {text}", numbered_counter

    if btype == "to_do":
        text = _rich_text_to_str(data.get("rich_text", []))
        mark = "x" if data.get("checked") else " "
        return f"{prefix}[{mark}] {text}", 0

    if btype == "toggle":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}▶ {text}", 0

    if btype == "code":
        text = _rich_text_to_str(data.get("rich_text", []))
        lang = data.get("language", "")
        return f"{prefix}```{lang}\n{prefix}{text}\n{prefix}```", 0

    if btype == "quote":
        text = _rich_text_to_str(data.get("rich_text", []))
        return f"{prefix}> {text}", 0

    if btype == "callout":
        text = _rich_text_to_str(data.get("rich_text", []))
        emoji = data.get("icon", {}).get("emoji", "ℹ️")
        return f"{prefix}{emoji} {text}", 0

    if btype == "divider":
        return f"{prefix}---", 0

    if btype == "image":
        caption = _rich_text_to_str(data.get("caption", []))
        label = f": {caption}" if caption else ""
        return f"{prefix}[Image{label}]", 0

    if btype == "child_page":
        title = data.get("title", "Untitled")
        return f"{prefix}[Child page: {title}]", 0

    if btype == "table_of_contents":
        return f"{prefix}[Table of contents]", 0

    if btype in ("column_list", "column", "synced_block"):
        # Container blocks — children fetched by caller; emit nothing here
        return "", 0

    # Fallback: extract rich_text if present
    if "rich_text" in data:
        text = _rich_text_to_str(data["rich_text"])
        if text:
            return f"{prefix}{text}", 0

    return "", 0


async def _fetch_all_children(
    block_id: str,
    client: httpx.AsyncClient,
    indent: int = 0,
    max_depth: int = 3,
) -> list[str]:
    """
    Recursively fetch all child blocks of block_id and convert to text lines.

    Paginates through all results (page_size=100). Recurses into blocks that
    have children up to max_depth levels deep.
    """
    if indent > max_depth:
        return [f"{'  ' * indent}[… nested content truncated …]"]

    lines: list[str] = []
    cursor: str | None = None
    numbered_counter = 0

    while True:
        params: dict[str, Any] = {"page_size": 100}
        if cursor:
            params["start_cursor"] = cursor

        resp = await client.get(
            f"{NOTION_API_BASE}/blocks/{block_id}/children",
            headers=_headers(),
            params=params,
        )
        resp.raise_for_status()
        payload = resp.json()

        for block in payload.get("results", []):
            line, numbered_counter = _block_to_line(block, indent, numbered_counter)
            if line:
                lines.append(line)

            if block.get("has_children"):
                child_lines = await _fetch_all_children(
                    block["id"], client, indent + 1, max_depth
                )
                lines.extend(child_lines)
                # Reset numbered counter after a child block section
                numbered_counter = 0

        if not payload.get("has_more"):
            break
        cursor = payload.get("next_cursor")

    return lines


def _extract_title(properties: dict) -> str:
    """Find the title field in a page's properties dict regardless of its key name."""
    for prop in properties.values():
        if prop.get("type") == "title":
            parts = prop.get("title", [])
            if parts:
                return _rich_text_to_str(parts)
    return "Untitled"


# ---------------------------------------------------------------------------
# MCP tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def search_notion(query: str) -> str:
    """
    Search across all Notion pages accessible to this integration.

    Returns a list of matching pages with their titles, IDs, URLs, and last-edited
    timestamps. Use get_notion_page(page_id) to fetch the full content of any result.

    Args:
        query: The search string to match against page titles and content.
    """
    if not NOTION_TOKEN:
        return "Error: NOTION_TOKEN is not configured."

    results: list[str] = []
    cursor: str | None = None

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            while True:
                body: dict[str, Any] = {
                    "query": query,
                    "filter": {"value": "page", "property": "object"},
                    "page_size": 20,
                }
                if cursor:
                    body["start_cursor"] = cursor

                resp = await client.post(
                    f"{NOTION_API_BASE}/search",
                    headers=_headers(),
                    json=body,
                )

                if resp.status_code == 401:
                    return "Error: Notion authentication failed — check NOTION_TOKEN."
                if resp.status_code == 429:
                    return "Error: Notion rate limit exceeded — please retry shortly."
                resp.raise_for_status()

                payload = resp.json()

                for page in payload.get("results", []):
                    page_id = page.get("id", "")
                    url = page.get("url", "")
                    last_edited = page.get("last_edited_time", "")
                    title = _extract_title(page.get("properties", {}))

                    results.append(
                        f"Title: {title}\n"
                        f"  ID:          {page_id}\n"
                        f"  URL:         {url}\n"
                        f"  Last edited: {last_edited}"
                    )
                    logger.debug("search_notion found page id=%s title=%r", page_id, title)

                if not payload.get("has_more"):
                    break
                cursor = payload.get("next_cursor")

    except httpx.HTTPStatusError as exc:
        logger.error("search_notion HTTP error: %s", exc)
        return f"Error: Notion API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("search_notion request error: %s", exc)
        return f"Error: Could not reach Notion API — {exc}."

    if not results:
        return f"No Notion pages found matching '{query}'."

    return f"Found {len(results)} page(s) matching '{query}':\n\n" + "\n\n".join(results)


@mcp.tool()
async def get_notion_page(page_id: str) -> str:
    """
    Fetch the full content of a Notion page and return it as plain text.

    Retrieves the page title, URL, last-edited time, and all block content
    (paragraphs, headings, lists, code blocks, callouts, etc.) recursively.

    Args:
        page_id: The Notion page UUID. Accepts both dashed (8-4-4-4-12) and
                 undashed 32-character formats, as well as IDs from page URLs.
    """
    if not NOTION_TOKEN:
        return "Error: NOTION_TOKEN is not configured."

    # Normalise to dashed UUID format
    clean = page_id.replace("-", "").strip()
    if len(clean) == 32:
        page_id = f"{clean[0:8]}-{clean[8:12]}-{clean[12:16]}-{clean[16:20]}-{clean[20:32]}"
    else:
        return f"Error: '{page_id}' does not look like a valid Notion page ID (expected 32 hex chars)."

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            # 1. Page metadata
            page_resp = await client.get(
                f"{NOTION_API_BASE}/pages/{page_id}",
                headers=_headers(),
            )

            if page_resp.status_code == 401:
                return "Error: Notion authentication failed — check NOTION_TOKEN."
            if page_resp.status_code == 404:
                return (
                    f"Error: Page '{page_id}' not found. "
                    "Verify the page ID and that the page is shared with your integration."
                )
            if page_resp.status_code == 429:
                return "Error: Notion rate limit exceeded — please retry shortly."
            page_resp.raise_for_status()

            page_data = page_resp.json()
            title = _extract_title(page_data.get("properties", {}))
            url = page_data.get("url", "")
            last_edited = page_data.get("last_edited_time", "")

            logger.debug("get_notion_page id=%s title=%r", page_id, title)

            # 2. Full block tree
            block_lines = await _fetch_all_children(page_id, client)

    except httpx.HTTPStatusError as exc:
        logger.error("get_notion_page HTTP error: %s", exc)
        return f"Error fetching page content: HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        logger.error("get_notion_page request error: %s", exc)
        return f"Error: Could not reach Notion API — {exc}."

    content = "\n".join(line for line in block_lines if line is not None)

    header = f"# {title}\nURL: {url}\nLast edited: {last_edited}\n\n"

    if not content.strip():
        return header + "(This page has no text content.)"

    return header + content


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
