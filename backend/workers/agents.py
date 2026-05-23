"""
Specialist agents — one focused Claude + MCP agent per data source.

Each agent:
- Has a system prompt scoped exclusively to its own data source
- Accepts a pre-built mcp_spec tuple (token injection stays in BaseWorker)
- Runs a single Claude agentic loop via _call_agent()
- Returns a structured AgentResult

Workers call _run_agents() on BaseWorker, which uses asyncio.gather()
to run only the agents that the user actually asked for in parallel.
"""

import json
import logging
import re
import sys
from contextlib import AsyncExitStack
from dataclasses import dataclass, field
from pathlib import Path

import anthropic
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

logger = logging.getLogger(__name__)
MODEL = "claude-sonnet-4-6"
_PROJECT_ROOT = str(Path(__file__).parent.parent.parent)


# ---------------------------------------------------------------------------
# AgentResult
# ---------------------------------------------------------------------------

@dataclass
class AgentResult:
    """Structured result returned by every specialist agent."""
    source: str                                               # "gmail", "github", etc.
    summary: str                                              # markdown summary
    raw_items: list[dict] = field(default_factory=list)       # tool call log entries
    draft_actions: list[dict] = field(default_factory=list)   # drafted replies (comms)
    error: str | None = None


# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

def _extract_draft_actions(text: str) -> list[dict]:
    """
    Pull draft_actions from the last ```[json]...``` block that contains the key.
    Uses fence-based extraction so that } characters inside reply body text
    (common in code snippets) do not break the regex match.
    Each action must have at minimum {type, platform, body}.
    """
    blocks = re.findall(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)
    for block in reversed(blocks):
        stripped = block.strip()
        if not stripped.startswith("{"):
            continue
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError:
            continue
        if "draft_actions" not in data:
            continue
        actions = data.get("draft_actions", [])
        if not isinstance(actions, list):
            continue
        valid = [
            a for a in actions
            if isinstance(a, dict) and all(k in a for k in ("type", "platform", "body"))
        ]
        return valid
    return []


async def _call_agent(
    system_prompt: str,
    user_message: str,
    mcp_spec: tuple,
    api_key: str,
    max_iterations: int = 8,
) -> tuple[str, list[dict]]:
    """
    Single-server Claude agentic loop.

    Opens one MCP server subprocess, runs a tool-use loop until end_turn,
    and returns (full_text, tool_calls_log).  All token injection is
    already baked into mcp_spec by the time this is called.
    """
    client = anthropic.AsyncAnthropic(api_key=api_key)
    tool_calls_log: list[dict] = []
    full_text = ""

    cmd, args = mcp_spec[0], mcp_spec[1]
    env = mcp_spec[2] if len(mcp_spec) == 3 else None

    try:
        async with AsyncExitStack() as stack:
            params = StdioServerParameters(
                command=cmd, args=args, env=env, cwd=_PROJECT_ROOT
            )
            read, write = await stack.enter_async_context(stdio_client(params))
            session: ClientSession = await stack.enter_async_context(
                ClientSession(read, write)
            )
            await session.initialize()

            tools_result = await session.list_tools()
            anthropic_tools = [
                {
                    "name": t.name,
                    "description": t.description or "",
                    "input_schema": t.inputSchema,
                }
                for t in tools_result.tools
            ]
            logger.debug(
                "_call_agent source=%s tools=%s",
                cmd, [t["name"] for t in anthropic_tools],
            )

            messages: list[dict] = [{"role": "user", "content": user_message}]

            for iteration in range(max_iterations):
                is_last = iteration == max_iterations - 1
                response = await client.messages.create(
                    model=MODEL,
                    max_tokens=4096,
                    system=system_prompt,
                    messages=messages,
                    tools=anthropic_tools if not is_last else [],
                )
                logger.debug(
                    "_call_agent iter=%d stop=%s", iteration, response.stop_reason
                )

                if response.stop_reason == "end_turn":
                    full_text = "".join(
                        b.text for b in response.content if hasattr(b, "text")
                    )
                    break

                if response.stop_reason == "tool_use":
                    assistant_content: list[dict] = []
                    tool_results: list[dict] = []

                    for block in response.content:
                        if block.type == "text":
                            assistant_content.append({"type": "text", "text": block.text})
                        elif block.type == "tool_use":
                            assistant_content.append({
                                "type": "tool_use",
                                "id": block.id,
                                "name": block.name,
                                "input": block.input,
                            })
                            call_result = await session.call_tool(
                                block.name, dict(block.input)
                            )
                            tool_output = "\n".join(
                                c.text for c in call_result.content if hasattr(c, "text")
                            )
                            logger.debug(
                                "_call_agent tool=%s → %d chars",
                                block.name, len(tool_output),
                            )
                            tool_calls_log.append({
                                "tool": block.name,
                                "input": block.input,
                                "output_snippet": tool_output[:500],
                            })
                            tool_results.append({
                                "type": "tool_result",
                                "tool_use_id": block.id,
                                "content": tool_output,
                            })

                    messages.append({"role": "assistant", "content": assistant_content})
                    messages.append({"role": "user", "content": tool_results})

                else:
                    full_text = "".join(
                        b.text for b in response.content if hasattr(b, "text")
                    )
                    break

    except Exception as exc:
        logger.error("_call_agent error: %s", exc, exc_info=True)
        return f"Error: {exc}", tool_calls_log

    return full_text, tool_calls_log


# ---------------------------------------------------------------------------
# GmailAgent
# ---------------------------------------------------------------------------

_GMAIL_SYSTEM_PROMPT = """\
You are the Gmail specialist agent for an AI workspace OS.

Your sole focus: scan the user's Gmail inbox, surface threads needing \
attention, and draft replies where appropriate.

## Instructions
1. Call `list_unread_gmail` to see unread messages
2. For threads that look important, call `get_gmail_thread` for full content
3. If the task mentions specific topics, call `search_gmail` with those terms
4. Identify which threads need a reply (direct questions, time-sensitive \
requests, threads unanswered > 24 h, anything flagged urgent)
5. Draft a concise, context-appropriate reply for each flagged thread

## Rules
- NEVER send or modify anything — drafting only
- If a tool returns an error, note it and stop gracefully
- If the inbox is empty or nothing needs attention, say so clearly

## Output
Write a markdown summary of what you found and any drafted replies. \
Then append exactly one JSON block:

```json
{
  "draft_actions": [
    {
      "type": "reply",
      "platform": "gmail",
      "to": "<sender email>",
      "subject": "Re: <original subject>",
      "thread_id": "<thread id>",
      "body": "<full draft reply text>"
    }
  ]
}
```

Use an empty array if nothing needs a reply.\
"""


class GmailAgent:
    SYSTEM_PROMPT = _GMAIL_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Task: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please scan my Gmail inbox, identify threads needing attention, "
            "and draft replies where appropriate."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="gmail", summary=text, error=text)
        return AgentResult(
            source="gmail",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
            draft_actions=_extract_draft_actions(text),
        )


# ---------------------------------------------------------------------------
# SlackAgent
# ---------------------------------------------------------------------------

_SLACK_SYSTEM_PROMPT = """\
You are the Slack specialist agent for an AI workspace OS.

Your sole focus: scan the user's Slack workspace for messages needing \
attention and draft replies.

## Instructions
1. Call `list_unread_slack` to find recent unread messages
2. For important threads, call `get_slack_thread` for full context
3. If the task mentions specific topics or channels, call `search_slack`
4. Flag direct mentions, questions, and threads unanswered > 24 h
5. Draft contextual replies for each flagged item

## Rules
- NEVER send or modify anything — drafting only
- Match the tone of each conversation (casual vs formal)
- If a tool returns an error, note it and stop gracefully

## Output
Write a markdown summary of what you found. Then append exactly one JSON block:

```json
{
  "draft_actions": [
    {
      "type": "reply",
      "platform": "slack",
      "channel": "<channel id>",
      "thread_ts": "<parent message timestamp>",
      "body": "<full draft reply text>"
    }
  ]
}
```

Use an empty array if nothing needs a reply.\
"""


class SlackAgent:
    SYSTEM_PROMPT = _SLACK_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Task: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please scan my Slack workspace, identify messages needing attention, "
            "and draft replies where appropriate."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="slack", summary=text, error=text)
        return AgentResult(
            source="slack",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
            draft_actions=_extract_draft_actions(text),
        )


# ---------------------------------------------------------------------------
# GithubAgent
# ---------------------------------------------------------------------------

_GITHUB_SYSTEM_PROMPT = """\
You are the GitHub specialist agent for an AI workspace OS.

Your sole focus: fetch and summarise issues and pull requests from the \
configured repository.

## Instructions
1. Call `list_issues` with state="open" (use per_page=25 or more)
2. For the first 3 most important issues, call `get_issue` for full details \
   (title, body, labels, assignees, comment count, key discussion points)
3. Call `list_pull_requests` with state="open" to list open PRs
4. If the task mentions specific topics, call `search_issues` first

## Output
Write a markdown report with:

**Summary**: total open issues, total open PRs

**All open issues** — numbered list: #number, title, labels, assignees

**First 3 issues — detailed summaries**: title, full description, labels, \
assignees, comment count, any notable discussion

**Open PRs**: title, author, target branch, review status

End with exactly one JSON block (no draft_actions for GitHub):

```json
{"draft_actions": []}
```\
"""


class GithubAgent:
    SYSTEM_PROMPT = _GITHUB_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Task: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please list all open issues and PRs, and provide detailed "
            "summaries of the first 3 issues."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="github", summary=text, error=text)
        return AgentResult(
            source="github",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
            draft_actions=[],
        )


# ---------------------------------------------------------------------------
# NotionAgent
# ---------------------------------------------------------------------------

_NOTION_SYSTEM_PROMPT = """\
You are the Notion specialist agent for an AI workspace OS.

Your sole focus: search Notion for pages and content relevant to the \
user's query.

## Instructions
1. Call `search_notion` with the most relevant query terms
2. Try 2–3 query variants if the first attempt returns few results
3. For the most promising results (up to 5), call `get_notion_page` for \
   full content
4. Summarise the most relevant findings

## Output
Write a markdown summary:
- Relevant pages found (title, brief description)
- Key information extracted from the most relevant pages
- Note if Notion is not configured or returned no results\
"""


class NotionAgent:
    SYSTEM_PROMPT = _NOTION_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Search goal: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please search Notion for relevant pages and summarise what you find."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="notion", summary=text, error=text)
        return AgentResult(
            source="notion",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
        )


# ---------------------------------------------------------------------------
# ConfluenceAgent
# ---------------------------------------------------------------------------

_CONFLUENCE_SYSTEM_PROMPT = """\
You are the Confluence specialist agent for an AI workspace OS.

Your sole focus: search Confluence for documentation relevant to the \
user's query.

## Instructions
1. Call `search_confluence` with the most relevant query terms
2. Try different space keys or query variants if initial results are sparse
3. For the most relevant pages, call `get_confluence_page` for full content
4. Summarise what you found

## Output
Write a markdown summary:
- Relevant pages found (title, space, brief description)
- Key information from the most relevant pages
- Note if Confluence is not configured or returned no results\
"""


class ConfluenceAgent:
    SYSTEM_PROMPT = _CONFLUENCE_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Search goal: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please search Confluence for relevant documentation and "
            "summarise what you find."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="confluence", summary=text, error=text)
        return AgentResult(
            source="confluence",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
        )


# ---------------------------------------------------------------------------
# CalendarAgent
# ---------------------------------------------------------------------------

_CALENDAR_SYSTEM_PROMPT = """\
You are the Google Calendar specialist agent for an AI workspace OS.

Your sole focus: retrieve and summarise upcoming calendar events.

## Instructions
1. Call `list_events` for today and the next 7 days (use primary calendar)
2. For important events, call `get_event` for full details (attendees, \
   description, location)
3. Flag events that may need prep, a response, or a follow-up

## Output
Write a markdown summary grouped by day:
- Date heading (e.g., **Monday May 26**)
- Events: time, title, location/meeting link, key attendees
- Flag events needing prep or follow-up
- Note if Calendar is not connected or returned no events\
"""


class CalendarAgent:
    SYSTEM_PROMPT = _CALENDAR_SYSTEM_PROMPT

    def __init__(self, api_key: str) -> None:
        self._api_key = api_key

    async def run(self, task_goal: str, context: str, mcp_spec: tuple) -> AgentResult:
        user_message = (
            f"Task: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            "Please retrieve upcoming calendar events for the next 7 days "
            "and summarise them."
        )
        text, log = await _call_agent(
            self.SYSTEM_PROMPT, user_message, mcp_spec, self._api_key
        )
        if text.startswith("Error:"):
            return AgentResult(source="calendar", summary=text, error=text)
        return AgentResult(
            source="calendar",
            summary=text,
            raw_items=[{"tool": c["tool"], "snippet": c["output_snippet"]} for c in log],
        )
