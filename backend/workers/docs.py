"""
Docs worker — fetches relevant pages from Notion, Confluence, Slack, and Gmail
via specialist agents running in parallel, then synthesises everything into a
comprehensive document summary.  Never modifies or sends anything.

Checklist steps:
  fetch_notion     → NotionAgent (skipped if notion not in sources)
  fetch_confluence → ConfluenceAgent (skipped if confluence not in sources)
  fetch_slack      → SlackAgent (skipped if slack not in sources)
  fetch_email      → GmailAgent (skipped if gmail not in sources)
  connect_dots     → synthesis call combining all agent summaries
  present_summary  → always marked done
"""

import logging
from typing import AsyncGenerator

from backend.orchestrator import TaskDefinition
from backend.workers.base import BaseWorker, WorkerResult
from backend.workers.agents import AgentResult

logger = logging.getLogger(__name__)

# Default sources for docs when none were specified.
_DOCS_DEFAULT_SOURCES = ["notion", "confluence", "slack", "gmail"]

_SYNTHESIS_PROMPT = """\
You are the docs synthesiser for an AI workspace OS.

You have received content from multiple specialist agents (Notion, Confluence, \
Slack, Gmail). Your job: combine these into a single comprehensive markdown \
document.

Requirements:
- Open with a 2–3 sentence executive summary of what was found
- Have clearly labelled sections per source (## Notion, ## Confluence, etc.)
- Cite specific page titles, channel names, or senders where relevant
- Have a final ## Synthesis section that connects information across sources
- Note which sources were unavailable or returned no results
- Be thorough — do not truncate\
"""

# Maps checklist step IDs to the source label they cover
_STEP_TO_SOURCE = {
    "fetch_notion":     "notion",
    "fetch_confluence": "confluence",
    "fetch_slack":      "slack",
    "fetch_email":      "gmail",
}


def _build_raw_sources(agent_results: list[AgentResult]) -> list[dict]:
    raw: list[dict] = []
    seen: set[str] = set()
    for result in agent_results:
        for item in result.raw_items:
            key = f"{result.source}:{item.get('tool', '')}"
            if key in seen:
                continue
            seen.add(key)
            raw.append({
                "source": result.source,
                "title": item.get("tool", ""),
                "url": "",
                "snippet": item.get("snippet", "")[:500],
            })
    return raw


# ---------------------------------------------------------------------------
# DocsWorker
# ---------------------------------------------------------------------------

class DocsWorker(BaseWorker):
    """
    Worker for intent="docs".

    Dispatches to NotionAgent, ConfluenceAgent, SlackAgent, and GmailAgent
    in parallel. Only the sources the user requested are started. Then runs
    a synthesis call to produce a unified document summary.
    """

    async def run(self) -> AsyncGenerator[str, None]:  # type: ignore[override]
        task_sources = self._task.sources
        active_sources = set(task_sources if task_sources else _DOCS_DEFAULT_SOURCES)

        # ── Steps 1–4: mark each fetch step in_progress or skipped ────────
        for step_id, source in _STEP_TO_SOURCE.items():
            if source in active_sources:
                yield self._step_event(step_id, "in_progress")
            else:
                yield self._step_event(step_id, "skipped")

        # ── Run agents in parallel ─────────────────────────────────────────
        try:
            agent_results: list[AgentResult] = await self._run_agents(
                sources=list(active_sources),
                task_goal=self._task.task_goal,
                context=self._task.context,
                default_sources=_DOCS_DEFAULT_SOURCES,
            )
        except Exception as exc:
            logger.error("DocsWorker _run_agents exception: %s", exc, exc_info=True)
            for step_id, source in _STEP_TO_SOURCE.items():
                item = next((i for i in self._checklist if i.id == step_id), None)
                if item and item.status == "in_progress":
                    yield self._step_event(step_id, "skipped")
            yield self._step_event("connect_dots", "skipped")
            yield self._step_event("present_summary", "skipped")
            yield self._result_event(self._make_error_result(str(exc)))
            return

        logger.info(
            "DocsWorker agents completed: %s",
            [(r.source, "ok" if not r.error else "error") for r in agent_results],
        )

        # Mark each fetch step done or skipped based on agent result
        result_map = {r.source: r for r in agent_results}
        for step_id, source in _STEP_TO_SOURCE.items():
            if source not in active_sources:
                continue  # already marked skipped above
            agent = result_map.get(source)
            status = "done" if (agent and not agent.error) else "skipped"
            yield self._step_event(step_id, status)

        # ── Step 5: connect_dots ───────────────────────────────────────────
        yield self._step_event("connect_dots", "in_progress")

        raw_sources = _build_raw_sources(agent_results)
        all_failed = all(r.error for r in agent_results) if agent_results else True

        if all_failed:
            yield self._step_event("connect_dots", "skipped")
            yield self._step_event("present_summary", "skipped")
            yield self._result_event(
                self._make_error_result(
                    "Docs fetch failed — check Notion, Confluence, Slack, "
                    "and Gmail credentials in .env."
                )
            )
            return

        try:
            synthesis = await self._synthesize(
                agent_results=agent_results,
                task_goal=self._task.task_goal,
                context=self._task.context,
                system_prompt=_SYNTHESIS_PROMPT,
            )
        except Exception as exc:
            logger.error("DocsWorker synthesis exception: %s", exc, exc_info=True)
            synthesis = "\n\n---\n\n".join(
                f"## {r.source.title()}\n{r.summary}"
                for r in agent_results if not r.error
            )

        yield self._step_event("connect_dots", "done")

        # ── Step 6: present_summary ────────────────────────────────────────
        yield self._step_event("present_summary", "in_progress")
        yield self._step_event("present_summary", "done")

        yield self._text_event(synthesis)
        yield self._result_event(
            self._make_result(
                summary=synthesis or "No relevant documentation found for the given goal.",
                raw_sources=raw_sources,
            )
        )
