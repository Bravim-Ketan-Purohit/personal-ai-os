"""
GitHub MCP server — exposes tools for reading issues, pull requests,
and project kanban boards from a configured GitHub repository.

Run standalone: python -m backend.mcp_servers.github_server

Environment variables (injected by CodingWorker / workers at runtime):
  GITHUB_TOKEN  — Personal access token or OAuth token with repo + project scopes
  GITHUB_REPO   — Target repository in "owner/repo" format, e.g. "acme/backend-api"

Tools:
  list_issues          — List open/closed issues with labels and assignees
  get_issue            — Read a full issue including all comments
  list_pull_requests   — List PRs with status, reviewers, and merge state
  get_pull_request     — Read a full PR including review comments and diff summary
  search_issues        — Search issues and PRs using GitHub search syntax
  list_project_boards  — List GitHub Projects v2 attached to the repo
  get_project_items    — Fetch all kanban cards from a specific project board
"""

import logging
import os

import httpx
from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

mcp = FastMCP("github")

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
GITHUB_REPO = os.getenv("GITHUB_REPO", "")   # "owner/repo"

GITHUB_API_BASE = "https://api.github.com"
GITHUB_GRAPHQL = "https://api.github.com/graphql"

_MAX_COMMENT_CHARS = 500    # per-comment truncation threshold
_MAX_REVIEW_CHARS = 400


# ---------------------------------------------------------------------------
# Private helpers
# ---------------------------------------------------------------------------

def _headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def _repo_parts() -> tuple[str, str] | None:
    """Parse GITHUB_REPO into (owner, repo). Returns None if not set."""
    if "/" not in GITHUB_REPO:
        return None
    owner, repo = GITHUB_REPO.split("/", 1)
    return owner.strip(), repo.strip()


def _check_config() -> str | None:
    """Return an error string if token or repo are not configured."""
    if not GITHUB_TOKEN:
        return "Error: GITHUB_TOKEN is not configured."
    parts = _repo_parts()
    if not parts:
        return "Error: GITHUB_REPO is not configured (expected 'owner/repo' format)."
    return None


def _format_user(user: dict | None) -> str:
    if not user:
        return "unknown"
    return user.get("login", "unknown")


def _format_labels(labels: list[dict]) -> str:
    names = [lb.get("name", "") for lb in labels if lb.get("name")]
    return ", ".join(names) if names else "none"


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"… [truncated, {len(text) - limit} chars remaining]"


async def _graphql(query: str, variables: dict) -> dict:
    """Execute a GitHub GraphQL query. Raises httpx.HTTPStatusError on failure."""
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.post(
            GITHUB_GRAPHQL,
            headers=_headers(),
            json={"query": query, "variables": variables},
        )
        resp.raise_for_status()
        return resp.json()


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
async def list_issues(
    state: str = "open",
    labels: str = "",
    limit: int = 20,
) -> str:
    """
    List issues in the configured GitHub repository.

    Args:
        state:  "open", "closed", or "all". Defaults to "open".
        labels: Comma-separated label names to filter by (optional).
        limit:  Maximum number of issues to return (1–100). Defaults to 20.

    Returns:
        Formatted list of issues with number, title, author, assignees,
        labels, comment count, and URL.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]
    limit = min(max(1, limit), 100)

    params: dict = {"state": state, "per_page": limit}
    if labels:
        params["labels"] = labels

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/issues",
                headers=_headers(),
                params=params,
            )
            if resp.status_code == 401:
                return "Error: GitHub authentication failed — check GITHUB_TOKEN."
            if resp.status_code == 404:
                return f"Error: Repository '{owner}/{repo}' not found or not accessible."
            resp.raise_for_status()
            issues = resp.json()
    except httpx.HTTPStatusError as exc:
        return f"Error: GitHub API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub API — {exc}."

    # GitHub issues endpoint returns PRs too — filter them out
    real_issues = [i for i in issues if "pull_request" not in i]

    if not real_issues:
        return f"No {state} issues found in {owner}/{repo}."

    lines = [f"Issues in {owner}/{repo} (state={state}) — {len(real_issues)} result(s):\n"]
    for issue in real_issues:
        assignees = ", ".join(_format_user(a) for a in issue.get("assignees", [])) or "unassigned"
        lines.append(
            f"#{issue['number']} {issue['title']}\n"
            f"  Author:    {_format_user(issue.get('user'))}\n"
            f"  Assignees: {assignees}\n"
            f"  Labels:    {_format_labels(issue.get('labels', []))}\n"
            f"  Comments:  {issue.get('comments', 0)}\n"
            f"  Created:   {issue.get('created_at', '')[:10]}\n"
            f"  URL:       {issue.get('html_url', '')}"
        )
    return "\n\n".join(lines)


@mcp.tool()
async def get_issue(number: int) -> str:
    """
    Fetch a single GitHub issue in full, including the body and all comments.

    Args:
        number: The issue number (e.g. 42).

    Returns:
        Full issue body, metadata, and all comments (each truncated to 500 chars).
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            issue_resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/issues/{number}",
                headers=_headers(),
            )
            if issue_resp.status_code == 404:
                return f"Error: Issue #{number} not found in {owner}/{repo}."
            issue_resp.raise_for_status()
            issue = issue_resp.json()

            # Fetch comments
            comments_resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/issues/{number}/comments",
                headers=_headers(),
                params={"per_page": 50},
            )
            comments_resp.raise_for_status()
            comments = comments_resp.json()

    except httpx.HTTPStatusError as exc:
        return f"Error: GitHub API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub API — {exc}."

    assignees = ", ".join(_format_user(a) for a in issue.get("assignees", [])) or "unassigned"
    lines = [
        f"# Issue #{issue['number']}: {issue['title']}",
        f"State:     {issue.get('state', '')}",
        f"Author:    {_format_user(issue.get('user'))}",
        f"Assignees: {assignees}",
        f"Labels:    {_format_labels(issue.get('labels', []))}",
        f"Created:   {issue.get('created_at', '')[:10]}",
        f"URL:       {issue.get('html_url', '')}",
        f"\n## Body\n{issue.get('body') or '(no description)'}",
    ]

    if comments:
        lines.append(f"\n## Comments ({len(comments)})")
        for c in comments:
            body = _truncate(c.get("body") or "", _MAX_COMMENT_CHARS)
            lines.append(
                f"\n**{_format_user(c.get('user'))}** ({c.get('created_at', '')[:10]}):\n{body}"
            )
    else:
        lines.append("\n(No comments)")

    return "\n".join(lines)


@mcp.tool()
async def list_pull_requests(
    state: str = "open",
    limit: int = 20,
) -> str:
    """
    List pull requests in the configured GitHub repository.

    Args:
        state:  "open", "closed", or "all". Defaults to "open".
        limit:  Maximum number of PRs to return (1–100). Defaults to 20.

    Returns:
        Formatted list of PRs with number, title, author, reviewers,
        merge status, branch names, and URL.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]
    limit = min(max(1, limit), 100)

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls",
                headers=_headers(),
                params={"state": state, "per_page": limit},
            )
            if resp.status_code == 404:
                return f"Error: Repository '{owner}/{repo}' not found or not accessible."
            resp.raise_for_status()
            prs = resp.json()
    except httpx.HTTPStatusError as exc:
        return f"Error: GitHub API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub API — {exc}."

    if not prs:
        return f"No {state} pull requests found in {owner}/{repo}."

    lines = [f"Pull requests in {owner}/{repo} (state={state}) — {len(prs)} result(s):\n"]
    for pr in prs:
        reviewers = ", ".join(
            _format_user(r) for r in pr.get("requested_reviewers", [])
        ) or "none requested"
        merged = "merged" if pr.get("merged_at") else ("draft" if pr.get("draft") else state)
        lines.append(
            f"#{pr['number']} {pr['title']}\n"
            f"  Author:     {_format_user(pr.get('user'))}\n"
            f"  Status:     {merged}\n"
            f"  Reviewers:  {reviewers}\n"
            f"  Branch:     {pr.get('head', {}).get('ref', '')} → {pr.get('base', {}).get('ref', '')}\n"
            f"  Created:    {pr.get('created_at', '')[:10]}\n"
            f"  URL:        {pr.get('html_url', '')}"
        )
    return "\n\n".join(lines)


@mcp.tool()
async def get_pull_request(number: int) -> str:
    """
    Fetch a single pull request in full, including the description,
    review comments, and requested changes.

    Args:
        number: The PR number (e.g. 17).

    Returns:
        Full PR body, diff stats, review comments, and review decisions.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            pr_resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{number}",
                headers=_headers(),
            )
            if pr_resp.status_code == 404:
                return f"Error: PR #{number} not found in {owner}/{repo}."
            pr_resp.raise_for_status()
            pr = pr_resp.json()

            reviews_resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{number}/reviews",
                headers=_headers(),
                params={"per_page": 50},
            )
            reviews_resp.raise_for_status()
            reviews = reviews_resp.json()

            comments_resp = await client.get(
                f"{GITHUB_API_BASE}/repos/{owner}/{repo}/pulls/{number}/comments",
                headers=_headers(),
                params={"per_page": 50},
            )
            comments_resp.raise_for_status()
            review_comments = comments_resp.json()

    except httpx.HTTPStatusError as exc:
        return f"Error: GitHub API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub API — {exc}."

    reviewers = ", ".join(
        _format_user(r) for r in pr.get("requested_reviewers", [])
    ) or "none"
    merged = "merged" if pr.get("merged_at") else ("draft" if pr.get("draft") else pr.get("state", ""))

    lines = [
        f"# PR #{pr['number']}: {pr['title']}",
        f"State:      {merged}",
        f"Author:     {_format_user(pr.get('user'))}",
        f"Reviewers:  {reviewers}",
        f"Branch:     {pr.get('head', {}).get('ref', '')} → {pr.get('base', {}).get('ref', '')}",
        f"Commits:    {pr.get('commits', 0)}",
        f"Changes:    +{pr.get('additions', 0)} / -{pr.get('deletions', 0)} in {pr.get('changed_files', 0)} file(s)",
        f"Created:    {pr.get('created_at', '')[:10]}",
        f"URL:        {pr.get('html_url', '')}",
        f"\n## Description\n{pr.get('body') or '(no description)'}",
    ]

    if reviews:
        lines.append(f"\n## Reviews ({len(reviews)})")
        for rv in reviews:
            state_str = rv.get("state", "")
            body = _truncate(rv.get("body") or "(no comment)", _MAX_REVIEW_CHARS)
            lines.append(
                f"\n**{_format_user(rv.get('user'))}** — {state_str} ({rv.get('submitted_at', '')[:10]}):\n{body}"
            )

    if review_comments:
        lines.append(f"\n## Inline Comments ({len(review_comments)})")
        for rc in review_comments[:20]:  # cap at 20 inline comments
            body = _truncate(rc.get("body") or "", _MAX_COMMENT_CHARS)
            path = rc.get("path", "")
            line_num = rc.get("line") or rc.get("original_line", "")
            lines.append(
                f"\n**{_format_user(rc.get('user'))}** on `{path}:{line_num}`:\n{body}"
            )

    return "\n".join(lines)


@mcp.tool()
async def search_issues(query: str, limit: int = 20) -> str:
    """
    Search issues and pull requests in the configured repo using GitHub search syntax.

    Args:
        query: GitHub search query. Do NOT include repo: — it is added automatically.
               Examples: "bug label:bug", "memory leak is:pr is:merged",
                         "authentication is:open assignee:@me"
        limit: Maximum results to return (1–30). Defaults to 20.

    Returns:
        Matching issues and PRs with number, title, state, author, and URL.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]
    limit = min(max(1, limit), 30)
    full_query = f"{query} repo:{owner}/{repo}"

    try:
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.get(
                f"{GITHUB_API_BASE}/search/issues",
                headers=_headers(),
                params={"q": full_query, "per_page": limit},
            )
            if resp.status_code == 422:
                return f"Error: Invalid search query '{query}'."
            resp.raise_for_status()
            data = resp.json()
    except httpx.HTTPStatusError as exc:
        return f"Error: GitHub API returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub API — {exc}."

    items = data.get("items", [])
    total = data.get("total_count", 0)

    if not items:
        return f"No results for '{query}' in {owner}/{repo}."

    lines = [f"Search: '{query}' in {owner}/{repo} — {total} total, showing {len(items)}:\n"]
    for item in items:
        kind = "PR" if "pull_request" in item else "Issue"
        lines.append(
            f"[{kind}] #{item['number']} {item['title']}\n"
            f"  State:  {item.get('state', '')}\n"
            f"  Author: {_format_user(item.get('user'))}\n"
            f"  URL:    {item.get('html_url', '')}"
        )
    return "\n\n".join(lines)


@mcp.tool()
async def list_project_boards() -> str:
    """
    List GitHub Projects v2 associated with the configured repository.

    Returns:
        Project names, numbers, descriptions, and URLs. Use the project number
        with get_project_items() to fetch the kanban cards.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]

    query = """
    query($owner: String!, $repo: String!) {
      repository(owner: $owner, name: $repo) {
        projectsV2(first: 20) {
          nodes {
            number
            title
            shortDescription
            url
            closed
            items { totalCount }
          }
        }
      }
    }
    """

    try:
        data = await _graphql(query, {"owner": owner, "repo": repo})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            return "Error: GitHub authentication failed. Ensure GITHUB_TOKEN has 'project' scope."
        return f"Error: GitHub GraphQL returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub GraphQL API — {exc}."

    errors = data.get("errors")
    if errors:
        msg = "; ".join(e.get("message", "") for e in errors)
        return f"Error from GitHub GraphQL: {msg}"

    nodes = (
        data.get("data", {})
            .get("repository", {})
            .get("projectsV2", {})
            .get("nodes", [])
    )

    open_projects = [p for p in nodes if not p.get("closed")]

    if not open_projects:
        return f"No open GitHub Projects v2 found for {owner}/{repo}."

    lines = [f"GitHub Projects v2 for {owner}/{repo} ({len(open_projects)} open):\n"]
    for proj in open_projects:
        desc = proj.get("shortDescription") or "(no description)"
        item_count = proj.get("items", {}).get("totalCount", "?")
        lines.append(
            f"Project #{proj['number']}: {proj['title']}\n"
            f"  Description: {desc}\n"
            f"  Items:       {item_count}\n"
            f"  URL:         {proj.get('url', '')}"
        )
    return "\n\n".join(lines)


@mcp.tool()
async def get_project_items(project_number: int) -> str:
    """
    Fetch all kanban items from a GitHub Project v2 board.

    Args:
        project_number: The project number from list_project_boards() (e.g. 3).

    Returns:
        All cards in the project with their status field, title, type
        (Issue or PR), assignees, and URL.
    """
    err = _check_config()
    if err:
        return err

    owner, repo = _repo_parts()  # type: ignore[misc]

    query = """
    query($owner: String!, $repo: String!, $number: Int!) {
      repository(owner: $owner, name: $repo) {
        projectV2(number: $number) {
          title
          items(first: 100) {
            nodes {
              id
              fieldValues(first: 10) {
                nodes {
                  ... on ProjectV2ItemFieldSingleSelectValue {
                    name
                    field { ... on ProjectV2FieldCommon { name } }
                  }
                  ... on ProjectV2ItemFieldTextValue {
                    text
                    field { ... on ProjectV2FieldCommon { name } }
                  }
                  ... on ProjectV2ItemFieldIterationValue {
                    title
                    field { ... on ProjectV2FieldCommon { name } }
                  }
                }
              }
              content {
                ... on Issue {
                  number
                  title
                  state
                  url
                  assignees(first: 3) { nodes { login } }
                }
                ... on PullRequest {
                  number
                  title
                  state
                  url
                  assignees(first: 3) { nodes { login } }
                }
                ... on DraftIssue {
                  title
                  assignees(first: 3) { nodes { login } }
                }
              }
            }
          }
        }
      }
    }
    """

    try:
        data = await _graphql(query, {"owner": owner, "repo": repo, "number": project_number})
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code == 401:
            return "Error: GitHub authentication failed. Ensure GITHUB_TOKEN has 'project' scope."
        return f"Error: GitHub GraphQL returned HTTP {exc.response.status_code}."
    except httpx.RequestError as exc:
        return f"Error: Could not reach GitHub GraphQL API — {exc}."

    errors = data.get("errors")
    if errors:
        msg = "; ".join(e.get("message", "") for e in errors)
        return f"Error from GitHub GraphQL: {msg}"

    project = (
        data.get("data", {})
            .get("repository", {})
            .get("projectV2")
    )
    if not project:
        return f"Error: Project #{project_number} not found in {owner}/{repo}."

    items = project.get("items", {}).get("nodes", [])
    title = project.get("title", f"Project #{project_number}")

    if not items:
        return f"Project '{title}' has no items."

    lines = [f"# {title} — {len(items)} item(s)\n"]

    for item in items:
        content = item.get("content") or {}
        item_title = content.get("title", "(draft / no title)")
        number = content.get("number")
        state = content.get("state", "")
        url = content.get("url", "")
        assignees_nodes = content.get("assignees", {}).get("nodes", [])
        assignees = ", ".join(a.get("login", "") for a in assignees_nodes) or "unassigned"

        # Extract field values (status, iteration, etc.)
        field_parts: list[str] = []
        for fv in item.get("fieldValues", {}).get("nodes", []):
            field_name = (fv.get("field") or {}).get("name", "")
            value = fv.get("name") or fv.get("text") or fv.get("title") or ""
            if field_name and value:
                field_parts.append(f"{field_name}: {value}")

        ref = f"#{number}" if number else "(draft)"
        card_line = f"{ref} {item_title}"
        if state:
            card_line += f"  [{state}]"
        meta = "  " + " | ".join(field_parts) if field_parts else ""
        assignee_line = f"  Assignees: {assignees}"
        url_line = f"  URL: {url}" if url else ""

        lines.append("\n".join(filter(None, [card_line, meta, assignee_line, url_line])))

    return "\n\n".join(lines)


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
