"""
Search worker — fans out to specialist agents for each source the user named
(or all sources if none specified), then synthesises the findings.

Checklist steps:
  classify_query  → immediate (no agent needed)
  fan_out         → run all selected agents in parallel
  rank_results    → deduplicate and build raw_sources from agent items
  synthesise      → single Claude call to combine agent summaries
"""

import logging
from typing import AsyncGenerator

from backend.orchestrator import TaskDefinition
from backend.workers.base import BaseWorker, WorkerResult
from backend.workers.agents import AgentResult

logger = logging.getLogger(__name__)

# Default sources for search when user didn't name a specific one.
_SEARCH_DEFAULT_SOURCES = ["notion", "confluence", "slack", "gmail", "github"]

_SYNTHESIS_PROMPT = """\
You are the search synthesiser for an AI workspace OS.

You have received findings from multiple specialist agents. Your job: \
combine them into a single, coherent, well-structured markdown answer.

Requirements:
- Directly address the search goal
- Integrate information across sources — note connections and any contradictions
- Cite specific sources (page titles, channel names, issue numbers, email subjects)
- Highlight the most relevant findings prominently
- Note clearly which sources were unavailable or returned no results
- Be thorough — do not truncate\
"""


def _build_raw_sources(agent_results: list[AgentResult]) -> list[dict]:
    """Convert agent raw_items into the canonical raw_sources shape."""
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
# SearchWorker
# ---------------------------------------------------------------------------

class SearchWorker(BaseWorker):
    """
    Worker for intent="search".

    Dispatches to specialist agents for the sources the user named.
    Runs agents in parallel, then synthesises all findings with a
    single Claude call (no tools, just text-in text-out).
    """

    async def run(self) -> AsyncGenerator[str, None]:  # type: ignore[override]
        # ── Step 1: classify_query ────────────────────────────────────────
        yield self._step_event("classify_query", "in_progress")
        logger.debug(
            "SearchWorker classify_query: goal=%r context=%r sources=%r",
            self._task.task_goal, self._task.context, self._task.sources,
        )
        yield self._step_event("classify_query", "done")

        # ── Step 2: fan_out ───────────────────────────────────────────────
        yield self._step_event("fan_out", "in_progress")

        try:
            agent_results: list[AgentResult] = await self._run_agents(
                sources=self._task.sources,
                task_goal=self._task.task_goal,
                context=self._task.context,
                default_sources=_SEARCH_DEFAULT_SOURCES,
            )
        except Exception as exc:
            logger.error("SearchWorker _run_agents exception: %s", exc, exc_info=True)
            yield self._step_event("fan_out", "skipped")
            yield self._step_event("rank_results", "skipped")
            yield self._step_event("synthesise", "skipped")
            yield self._result_event(self._make_error_result(str(exc)))
            return

        logger.info(
            "SearchWorker agents completed: %s",
            [(r.source, "ok" if not r.error else "error") for r in agent_results],
        )
        yield self._step_event("fan_out", "done")

        # ── Step 3: rank_results ──────────────────────────────────────────
        yield self._step_event("rank_results", "in_progress")
        raw_sources = _build_raw_sources(agent_results)
        logger.info(
            "SearchWorker rank_results: %d raw source entries from %d agents",
            len(raw_sources), len(agent_results),
        )
        yield self._step_event("rank_results", "done")

        # ── Step 4: synthesise ────────────────────────────────────────────
        yield self._step_event("synthesise", "in_progress")

        all_failed = all(r.error for r in agent_results) if agent_results else True
        if all_failed:
            yield self._step_event("synthesise", "skipped")
            yield self._result_event(
                self._make_error_result(
                    "Search failed — no sources could be reached. "
                    "Check Notion, Confluence, Slack, and Gmail credentials in .env."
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
            logger.error("SearchWorker synthesis exception: %s", exc, exc_info=True)
            # Fall back to raw concatenation
            synthesis = "\n\n---\n\n".join(
                f"## {r.source.title()}\n{r.summary}"
                for r in agent_results if not r.error
            )

        yield self._step_event("synthesise", "done")
        yield self._text_event(synthesis)

        yield self._result_event(
            self._make_result(
                summary=synthesis or "No results found for the given query.",
                raw_sources=raw_sources,
            )
        )
