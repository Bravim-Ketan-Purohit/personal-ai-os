"""
BaseWorker ABC + WorkerResult dataclass.

All workers:
  - inherit BaseWorker
  - implement run() as an async generator that yields SSE strings
  - call self._step_event / _text_event / _result_event helpers
  - call self._call_claude_with_tools() to invoke Claude with live MCP tools
"""

import asyncio
import json
import logging
import os
import sys
from abc import ABC, abstractmethod
from contextlib import AsyncExitStack
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import AsyncGenerator

import anthropic
from dotenv import load_dotenv
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from sqlmodel import Session

from backend.orchestrator import ChecklistItem, TaskDefinition

load_dotenv()

logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODEL = "claude-sonnet-4-6"

# Project root — used as cwd when spawning MCP server subprocesses
_PROJECT_ROOT = str(Path(__file__).parent.parent.parent)


# ---------------------------------------------------------------------------
# WorkerResult  (canonical shape — never change field names)
# ---------------------------------------------------------------------------

@dataclass
class WorkerResult:
    summary: str                           # main answer / output for the user
    checklist_progress: list[ChecklistItem]  # updated checklist with statuses
    raw_sources: list[dict]                # list of {source, title, url, snippet}
    draft_actions: list[dict]              # optional [{type, to, body, ...}]
    error: str | None                      # None if successful


# ---------------------------------------------------------------------------
# SSE helpers  (shared by all workers — avoids circular import from orchestrator)
# ---------------------------------------------------------------------------

def _sse(event: str, data: dict) -> str:
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


def _parse_sse(event_str: str) -> tuple[str, dict]:
    """Parse a single SSE frame string into (event_type, data_dict)."""
    event_type = ""
    data: dict = {}
    for line in event_str.strip().splitlines():
        if line.startswith("event:"):
            event_type = line[6:].strip()
        elif line.startswith("data:"):
            try:
                data = json.loads(line[5:].strip())
            except json.JSONDecodeError:
                pass
    return event_type, data


# ---------------------------------------------------------------------------
# BaseWorker
# ---------------------------------------------------------------------------

class BaseWorker(ABC):
    """
    Abstract base for all worker agents.

    Subclasses implement run() as an async generator:

        async def run(self):
            yield self._step_event("step_id", "in_progress")
            # ... do work ...
            yield self._step_event("step_id", "done")
            yield self._text_event("Here is the answer.")
            result = self._make_result("Here is the answer.", raw_sources=[...])
            yield self._result_event(result)

    The orchestrator consumes run() and forwards every yielded SSE string
    to the StreamingResponse.
    """

    def __init__(self, task: TaskDefinition, session: Session) -> None:
        self._task = task
        self._session = session
        # Mutable checklist copy — helpers mutate statuses in-place
        self._checklist: list[ChecklistItem] = [
            ChecklistItem(item.id, item.label, "pending")
            for item in task.checklist
        ]
        # Populated by _call_claude_with_tools; used to build raw_sources
        self._tool_calls_log: list[dict] = []

    # ── Abstract interface ─────────────────────────────────────────────────

    @abstractmethod
    async def run(self) -> AsyncGenerator[str, None]:  # type: ignore[override]
        """
        Async generator.  Yields SSE event strings, terminates with a
        _result_event(). Subclasses must implement this.
        """
        # Unreachable body — the `yield` makes the abstract method itself an
        # async generator function so callers can do `async for _ in w.run()`
        # against an unimplemented subclass without a TypeError.
        return
        yield  # type: ignore[misc]

    # ── Checklist helpers ──────────────────────────────────────────────────

    def _find_step(self, step_id: str) -> ChecklistItem | None:
        return next((i for i in self._checklist if i.id == step_id), None)

    def _step_event(self, step_id: str, status: str) -> str:
        """
        Mutate the checklist item's status and return a formatted SSE string.
        Safe to call with unknown step_ids (returns empty string).
        """
        item = self._find_step(step_id)
        if item is None:
            logger.warning("_step_event: unknown step_id=%r", step_id)
            return ""
        item.status = status
        return _sse("checklist", asdict(item))

    def _text_event(self, content: str) -> str:
        return _sse("text", {"content": content})

    def _result_event(self, result: WorkerResult) -> str:
        return _sse("result", {
            "summary": result.summary,
            "checklist_progress": [asdict(i) for i in result.checklist_progress],
            "raw_sources": result.raw_sources,
            "draft_actions": result.draft_actions,
            "error": result.error,
        })

    # ── WorkerResult factories ─────────────────────────────────────────────

    def _make_result(
        self,
        summary: str,
        raw_sources: list[dict] | None = None,
        draft_actions: list[dict] | None = None,
    ) -> WorkerResult:
        """Build a successful WorkerResult from the current checklist state."""
        return WorkerResult(
            summary=summary,
            checklist_progress=list(self._checklist),
            raw_sources=raw_sources or [],
            draft_actions=draft_actions or [],
            error=None,
        )

    def _make_error_result(self, error: str) -> WorkerResult:
        """Build a WorkerResult that signals failure. Marks remaining steps skipped."""
        for item in self._checklist:
            if item.status == "pending":
                item.status = "skipped"
        return WorkerResult(
            summary=f"Worker failed: {error}",
            checklist_progress=list(self._checklist),
            raw_sources=[],
            draft_actions=[],
            error=error,
        )

    # ── Claude + MCP agentic loop ──────────────────────────────────────────

    async def _call_claude_with_tools(
        self,
        system_prompt: str,
        user_message: str,
        server_specs: list[tuple[str, list[str]] | tuple[str, list[str], dict[str, str]]],
        max_iterations: int = 10,
        max_tokens: int = 4096,
    ) -> AsyncGenerator[str, None]:
        """
        Async generator.

        Connects to MCP servers via stdio, runs a Claude agentic loop with
        tool use, and yields SSE text events.

        After this generator completes, self._tool_calls_log contains every
        tool call made and the truncated result — use this to build raw_sources.

        Args:
            system_prompt:   System prompt for the Claude call.
            user_message:    Initial user message.
            server_specs:    List of (command, args) or (command, args, env) specs.
                             e.g. [("python", ["-m", "backend.mcp_servers.notion_server"])]
                             Pass a 3-tuple to override env vars for a specific server.
            max_iterations:  Maximum tool-use turns before forcing end_turn.
        """
        if not ANTHROPIC_API_KEY:
            yield _sse("error", {"message": "ANTHROPIC_API_KEY is not configured."})
            return

        client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
        self._tool_calls_log = []

        try:
            async with AsyncExitStack() as stack:
                # Open all MCP server connections concurrently
                sessions: list[tuple[ClientSession, set[str]]] = []
                anthropic_tools: list[dict] = []

                for spec in server_specs:
                    cmd, args = spec[0], spec[1]
                    env = spec[2] if len(spec) == 3 else None  # type: ignore[misc]
                    params = StdioServerParameters(
                        command=cmd,
                        args=args,
                        env=env,    # None → inherit parent; dict → explicit override
                        cwd=_PROJECT_ROOT,
                    )
                    read, write = await stack.enter_async_context(stdio_client(params))
                    session: ClientSession = await stack.enter_async_context(
                        ClientSession(read, write)
                    )
                    await session.initialize()

                    tools_result = await session.list_tools()
                    tool_names: set[str] = set()

                    for tool in tools_result.tools:
                        anthropic_tools.append({
                            "name": tool.name,
                            "description": tool.description or "",
                            "input_schema": tool.inputSchema,
                        })
                        tool_names.add(tool.name)
                        logger.debug("registered MCP tool: %s", tool.name)

                    sessions.append((session, tool_names))

                # ── Agentic loop ───────────────────────────────────────────
                messages: list[dict] = [{"role": "user", "content": user_message}]

                for iteration in range(max_iterations):
                    is_last = iteration == max_iterations - 1

                    response = await client.messages.create(
                        model=MODEL,
                        max_tokens=max_tokens,
                        system=system_prompt,
                        messages=messages,
                        tools=anthropic_tools if not is_last else [],
                    )

                    logger.debug(
                        "_call_claude_with_tools iter=%d stop_reason=%s",
                        iteration, response.stop_reason,
                    )

                    if response.stop_reason == "end_turn":
                        # Final answer — yield full text as a single event
                        full_text = "".join(
                            block.text
                            for block in response.content
                            if hasattr(block, "text")
                        )
                        if full_text:
                            yield _sse("text", {"content": full_text})
                        break

                    if response.stop_reason == "tool_use":
                        # Process every tool_use block in this response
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

                                # Find which session owns this tool
                                tool_output = f"Tool '{block.name}' not found in any MCP server."
                                for sess, names in sessions:
                                    if block.name in names:
                                        logger.debug(
                                            "calling MCP tool=%s input=%s",
                                            block.name, str(block.input)[:200],
                                        )
                                        call_result = await sess.call_tool(
                                            block.name, dict(block.input)
                                        )
                                        tool_output = "\n".join(
                                            c.text
                                            for c in call_result.content
                                            if hasattr(c, "text")
                                        )
                                        logger.debug(
                                            "MCP tool=%s returned %d chars",
                                            block.name, len(tool_output),
                                        )
                                        break

                                # Log for raw_sources
                                self._tool_calls_log.append({
                                    "tool": block.name,
                                    "input": block.input,
                                    "output_snippet": tool_output[:500],
                                })

                                tool_results.append({
                                    "type": "tool_result",
                                    "tool_use_id": block.id,
                                    "content": tool_output,
                                })

                        # Extend messages for next turn
                        messages.append({"role": "assistant", "content": assistant_content})
                        messages.append({"role": "user", "content": tool_results})

                    else:
                        # Unexpected stop_reason — treat as end_turn
                        full_text = "".join(
                            block.text
                            for block in response.content
                            if hasattr(block, "text")
                        )
                        if full_text:
                            yield _sse("text", {"content": full_text})
                        break

        except Exception as exc:
            logger.error("_call_claude_with_tools error: %s", exc, exc_info=True)
            yield _sse("error", {"message": f"Worker tool call failed: {exc}"})

    # ── MCP server spec helper ────────────────────────────────────────────

    @staticmethod
    def _mcp_spec(module: str) -> tuple[str, list[str]]:
        """
        Return a (command, args) spec to launch an MCP stdio server.

        Uses sys.executable so the subprocess runs in the same virtualenv
        and inherits all environment variables.

        Example:
            self._mcp_spec("backend.mcp_servers.notion_server")
            → ("/path/to/.venv/bin/python", ["-m", "backend.mcp_servers.notion_server"])
        """
        return sys.executable, ["-m", module]

    @staticmethod
    def _mcp_spec_with_env(
        module: str, extra_env: dict[str, str]
    ) -> tuple[str, list[str], dict[str, str]]:
        """
        Like _mcp_spec but returns a (command, args, env) triple.

        The returned env merges os.environ with extra_env so the subprocess
        inherits everything from the parent (including .env variables) plus
        the caller-supplied overrides.

        Example:
            self._mcp_spec_with_env(
                "backend.mcp_servers.codebase_server",
                {"WORKSPACE_PATH": "/Users/me/my-project"},
            )
        """
        import os as _os
        merged_env = {**_os.environ, **extra_env}
        return sys.executable, ["-m", module], merged_env

    # ── Google OAuth helpers ──────────────────────────────────────────────

    async def _google_token(self) -> str | None:
        """
        Return a valid Google OAuth access token from the DB.

        Refreshes it first if it has expired.  Returns None if no GoogleConfig
        row exists (Google not connected via OAuth).
        """
        import httpx as _httpx
        from datetime import datetime, timedelta
        from backend.models import GoogleConfig
        from sqlmodel import select as _select

        try:
            config = self._session.exec(_select(GoogleConfig)).first()
            if config is None:
                return None

            # Refresh if expired (token_expiry is naive UTC)
            now = datetime.utcnow()
            if config.token_expiry and config.token_expiry <= now:
                g_id = os.getenv("GOOGLE_CLIENT_ID") or os.getenv("GMAIL_CLIENT_ID", "")
                g_secret = os.getenv("GOOGLE_CLIENT_SECRET") or os.getenv("GMAIL_CLIENT_SECRET", "")
                if not (g_id and g_secret and config.refresh_token):
                    logger.warning("_google_token: cannot refresh — missing credentials or refresh_token")
                    return config.access_token  # try the expired token anyway

                async with _httpx.AsyncClient(timeout=15.0) as client:
                    resp = await client.post(
                        "https://oauth2.googleapis.com/token",
                        data={
                            "client_id": g_id,
                            "client_secret": g_secret,
                            "refresh_token": config.refresh_token,
                            "grant_type": "refresh_token",
                        },
                    )
                    if resp.status_code == 200:
                        token_data = resp.json()
                        config.access_token = token_data["access_token"]
                        expires_in = token_data.get("expires_in", 3600)
                        config.token_expiry = datetime.utcnow() + timedelta(seconds=expires_in - 60)
                        self._session.add(config)
                        self._session.commit()
                        self._session.refresh(config)
                        logger.info("_google_token: access token refreshed")
                    else:
                        logger.warning(
                            "_google_token: refresh failed %d: %s",
                            resp.status_code, resp.text[:200],
                        )

            return config.access_token

        except Exception as exc:
            logger.warning("_google_token error: %s", exc)
            return None

    async def _gmail_spec(
        self,
    ) -> tuple[str, list[str]] | tuple[str, list[str], dict[str, str]]:
        """
        Return an MCP spec for gmail_server.

        If Google is connected via OAuth, injects the fresh access token as
        GMAIL_ACCESS_TOKEN so the server skips its own refresh-token exchange.
        Falls back to the plain spec (which reads GMAIL_* credentials from .env).
        """
        token = await self._google_token()
        if token:
            logger.debug("_gmail_spec: using OAuth token from DB")
            return self._mcp_spec_with_env(
                "backend.mcp_servers.gmail_server",
                {"GMAIL_ACCESS_TOKEN": token},
            )
        return self._mcp_spec("backend.mcp_servers.gmail_server")

    async def _calendar_spec(
        self,
    ) -> tuple[str, list[str], dict[str, str]] | None:
        """
        Return an MCP spec for calendar_server, or None if Google is not connected.

        Calendar access requires the Google OAuth token — there is no env-var
        fallback for Calendar (unlike Gmail which has a legacy refresh path).
        """
        token = await self._google_token()
        if token:
            logger.debug("_calendar_spec: using OAuth token from DB")
            return self._mcp_spec_with_env(
                "backend.mcp_servers.calendar_server",
                {"GOOGLE_CALENDAR_ACCESS_TOKEN": token},
            )
        return None

    def _notion_spec(self) -> tuple:
        """
        Return an MCP spec for the Notion server.

        Injects NOTION_TOKEN from the DB OAuth row when present, falling back
        to the plain spec (which reads from .env).
        """
        from backend.models import NotionConfig
        from sqlmodel import select as _select
        try:
            config = self._session.exec(_select(NotionConfig)).first()
            if config and config.access_token:
                logger.debug("BaseWorker._notion_spec: using OAuth token from DB")
                return self._mcp_spec_with_env(
                    "backend.mcp_servers.notion_server",
                    {"NOTION_TOKEN": config.access_token},
                )
        except Exception as exc:
            logger.warning("BaseWorker._notion_spec error: %s", exc)
        return self._mcp_spec("backend.mcp_servers.notion_server")

    def _github_spec(self) -> tuple | None:
        """
        Return an MCP spec for the GitHub server, or None if not configured.

        Requires a GithubConfig row with an access_token and a repo_owner/repo_name.
        """
        from backend.models import GithubConfig
        from sqlmodel import select as _select
        try:
            config = self._session.exec(_select(GithubConfig)).first()
            if not config or not config.access_token:
                return None
            if not config.repo_owner or not config.repo_name:
                return None
            return self._mcp_spec_with_env(
                "backend.mcp_servers.github_server",
                {
                    "GITHUB_TOKEN": config.access_token,
                    "GITHUB_REPO": f"{config.repo_owner}/{config.repo_name}",
                },
            )
        except Exception as exc:
            logger.warning("BaseWorker._github_spec error: %s", exc)
            return None

    # ── Specialist agent coordinator ──────────────────────────────────────

    async def _run_agents(
        self,
        sources: list[str],
        task_goal: str,
        context: str,
        default_sources: list[str] | None = None,
    ) -> list:
        """
        Run specialist agents in parallel for the given sources.

        sources:         from TaskDefinition.sources (what the user named)
        default_sources: fallback when sources is empty (intent-specific)

        Only sources that have a valid MCP spec are launched. Returns a list
        of AgentResult objects in the same order as the resolved source list.
        """
        from backend.workers.agents import (
            AgentResult,
            CalendarAgent,
            ConfluenceAgent,
            GithubAgent,
            GmailAgent,
            NotionAgent,
            SlackAgent,
        )

        _AGENT_CLASSES = {
            "gmail":      GmailAgent,
            "slack":      SlackAgent,
            "github":     GithubAgent,
            "notion":     NotionAgent,
            "confluence": ConfluenceAgent,
            "calendar":   CalendarAgent,
        }

        # Resolve which sources to run
        run_sources = sources if sources else (default_sources or [])
        run_sources = [s for s in run_sources if s in _AGENT_CLASSES]

        if not run_sources:
            return []

        # Build MCP specs (some require await)
        gmail_spec = await self._gmail_spec()
        calendar_spec = await self._calendar_spec()

        spec_map: dict[str, tuple | None] = {
            "gmail":      gmail_spec,
            "slack":      self._mcp_spec("backend.mcp_servers.slack_server"),
            "github":     self._github_spec(),
            "notion":     self._notion_spec(),
            "confluence": self._mcp_spec("backend.mcp_servers.confluence_server"),
            "calendar":   calendar_spec,
        }

        # Drop sources whose spec resolved to None (not configured)
        run_sources = [s for s in run_sources if spec_map.get(s) is not None]

        if not run_sources:
            logger.warning("_run_agents: no configured specs for sources=%s", sources)
            return []

        logger.info("_run_agents: launching agents=%s", run_sources)

        coros = [
            _AGENT_CLASSES[source](api_key=ANTHROPIC_API_KEY).run(
                task_goal=task_goal,
                context=context,
                mcp_spec=spec_map[source],
            )
            for source in run_sources
        ]

        raw = await asyncio.gather(*coros, return_exceptions=True)

        results = []
        for source, result in zip(run_sources, raw):
            if isinstance(result, Exception):
                logger.error("_run_agents: %s agent raised: %s", source, result)
                results.append(
                    AgentResult(
                        source=source,
                        summary=f"Agent error: {result}",
                        error=str(result),
                    )
                )
            else:
                results.append(result)

        return results

    async def _synthesize(
        self,
        agent_results: list,
        task_goal: str,
        context: str,
        system_prompt: str,
    ) -> str:
        """
        Non-streaming synthesis call that combines multiple agent summaries
        into a single coherent markdown answer. Returns the full text.
        """
        summaries = "\n\n".join(
            f"### {r.source.title()} findings:\n{r.summary}"
            for r in agent_results
            if not r.error and r.summary.strip()
        )

        if not summaries:
            return "No results found from any of the searched sources."

        user_msg = (
            f"Task: {task_goal}\n"
            f"Context: {context or 'none'}\n\n"
            f"Findings from each specialist agent:\n\n{summaries}\n\n"
            "Please synthesise these into a comprehensive, well-structured answer."
        )

        if not ANTHROPIC_API_KEY:
            return summaries  # fall back to raw concatenation

        client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)
        try:
            response = await client.messages.create(
                model=MODEL,
                max_tokens=8192,
                system=system_prompt,
                messages=[{"role": "user", "content": user_msg}],
            )
            return response.content[0].text if response.content else summaries
        except Exception as exc:
            logger.error("_synthesize error: %s", exc)
            return summaries
