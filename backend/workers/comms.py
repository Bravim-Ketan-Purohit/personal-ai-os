"""
Comms worker — coordinator that dispatches to specialist agents based on the
sources the user explicitly named in their message.

Only the requested sources are started. "Check emails and github" launches
GmailAgent + GithubAgent; Slack never starts.

Checklist steps:
  scan_gmail     → GmailAgent (skipped if gmail not in sources)
  scan_slack     → SlackAgent (skipped if slack not in sources)
  flag_urgent    → aggregate draft_actions from all agent results
  draft_replies  → surface draft previews
  await_approval → always marked done (user reviews via WorkerResult)
"""

import logging
from typing import AsyncGenerator

from backend.orchestrator import TaskDefinition
from backend.workers.base import BaseWorker, WorkerResult
from backend.workers.agents import AgentResult

logger = logging.getLogger(__name__)

# Default sources for comms when the user didn't name any specific source.
# GitHub is intentionally excluded from defaults — user must ask for it.
_COMMS_DEFAULT_SOURCES = ["gmail", "slack"]


def _build_raw_sources(agent_results: list[AgentResult]) -> list[dict]:
    """Convert agent raw_items into the canonical raw_sources shape."""
    raw: list[dict] = []
    for result in agent_results:
        for item in result.raw_items:
            raw.append({
                "source": result.source,
                "title": item.get("tool", ""),
                "url": "",
                "snippet": item.get("snippet", "")[:500],
            })
    return raw


def _combined_summary(agent_results: list[AgentResult]) -> str:
    """Concatenate each agent's summary under its own section heading."""
    sections: list[str] = []
    for result in agent_results:
        heading = f"## {result.source.title()}"
        body = result.summary if not result.error else f"*{result.summary}*"
        sections.append(f"{heading}\n\n{body}")
    return "\n\n---\n\n".join(sections) if sections else ""


# ---------------------------------------------------------------------------
# CommsWorker
# ---------------------------------------------------------------------------

class CommsWorker(BaseWorker):
    """
    Worker for intent="comms".

    Reads task.sources to decide which specialist agents to launch.
    Agents run in parallel via asyncio.gather. Only the agents for sources
    the user named are started — no spurious Slack/Notion calls.
    """

    async def run(self) -> AsyncGenerator[str, None]:  # type: ignore[override]
        task_sources = self._task.sources  # e.g. ["gmail", "github"]

        # Resolve the active source set
        active = set(task_sources if task_sources else _COMMS_DEFAULT_SOURCES)

        # ── Step 1: scan_gmail ────────────────────────────────────────────
        if "gmail" in active:
            yield self._step_event("scan_gmail", "in_progress")
        else:
            yield self._step_event("scan_gmail", "skipped")

        # ── Step 2: scan_slack ────────────────────────────────────────────
        if "slack" in active:
            yield self._step_event("scan_slack", "in_progress")
        else:
            yield self._step_event("scan_slack", "skipped")

        # ── Run agents in parallel ────────────────────────────────────────
        try:
            agent_results: list[AgentResult] = await self._run_agents(
                sources=list(active),
                task_goal=self._task.task_goal,
                context=self._task.context,
                default_sources=_COMMS_DEFAULT_SOURCES,
            )
        except Exception as exc:
            logger.error("CommsWorker _run_agents exception: %s", exc, exc_info=True)
            for step in ("scan_gmail", "scan_slack", "flag_urgent",
                         "draft_replies", "await_approval"):
                item = next((i for i in self._checklist if i.id == step), None)
                if item and item.status == "in_progress":
                    yield self._step_event(step, "skipped")
            yield self._result_event(self._make_error_result(str(exc)))
            return

        logger.info(
            "CommsWorker agents completed: %s",
            [(r.source, "ok" if not r.error else "error") for r in agent_results],
        )

        # Mark scan steps done/skipped based on agent results
        result_sources = {r.source for r in agent_results}
        if "gmail" in active:
            gmail_result = next((r for r in agent_results if r.source == "gmail"), None)
            status = "done" if (gmail_result and not gmail_result.error) else "skipped"
            yield self._step_event("scan_gmail", status)

        if "slack" in active:
            slack_result = next((r for r in agent_results if r.source == "slack"), None)
            status = "done" if (slack_result and not slack_result.error) else "skipped"
            yield self._step_event("scan_slack", status)

        # ── Step 3: flag_urgent ───────────────────────────────────────────
        yield self._step_event("flag_urgent", "in_progress")
        all_draft_actions: list[dict] = []
        for r in agent_results:
            all_draft_actions.extend(r.draft_actions)
        logger.info(
            "CommsWorker flag_urgent: %d total draft actions across %d agents",
            len(all_draft_actions), len(agent_results),
        )
        yield self._step_event("flag_urgent", "done")

        # ── Step 4: draft_replies ─────────────────────────────────────────
        yield self._step_event("draft_replies", "in_progress")
        for i, action in enumerate(all_draft_actions, start=1):
            platform = action.get("platform", "unknown")
            subject = action.get("subject") or action.get("channel") or f"Item {i}"
            preview = action.get("body", "")[:200]
            yield self._text_event(
                f"**Draft {i}/{len(all_draft_actions)}** ({platform}) — {subject}\n{preview}…"
            )
        yield self._step_event("draft_replies", "done")

        # ── Step 5: await_approval ────────────────────────────────────────
        yield self._step_event("await_approval", "in_progress")
        yield self._step_event("await_approval", "done")

        # ── Build combined summary and emit result ────────────────────────
        full_summary = _combined_summary(agent_results)
        raw_sources = _build_raw_sources(agent_results)

        all_failed = all(r.error for r in agent_results) if agent_results else True

        if all_failed:
            result = self._make_error_result(
                "All comms agents failed — check Gmail, Slack, and GitHub credentials."
            )
        else:
            yield self._text_event(full_summary)
            result = self._make_result(
                summary=full_summary or "No messages found requiring attention.",
                raw_sources=raw_sources,
                draft_actions=all_draft_actions,
            )

        yield self._result_event(result)
