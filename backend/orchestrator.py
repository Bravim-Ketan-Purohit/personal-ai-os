"""
Orchestrator — intent classifier, task definer, checklist generator, and worker router.

Flow for every /chat request:
  1. classify_intent()  → TaskDefinition  (non-streaming Claude call)
  2. orchestrate()       → AsyncGenerator[str, None]  (SSE event stream)
     a. event: status         — classifying started
     b. event: task_definition — full TaskDefinition JSON + DB id
     c. event: checklist       — per-step status updates from the worker
     d. event: text            — streamed response text from the worker
     e. event: done            — terminal event
"""

import json
import logging
import os
import re
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import AsyncGenerator

import anthropic
from dotenv import load_dotenv
from sqlmodel import Session

from backend.models import TaskHistory

load_dotenv()

logger = logging.getLogger(__name__)

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
MODEL = "claude-sonnet-4-6"


# ---------------------------------------------------------------------------
# Data contracts  (canonical shapes — field names must never change)
# ---------------------------------------------------------------------------

@dataclass
class ChecklistItem:
    id: str      # snake_case step identifier
    label: str   # human-readable label
    status: str  # "pending" | "in_progress" | "done" | "skipped"


@dataclass
class TaskDefinition:
    intent: str              # "coding" | "docs" | "search" | "comms" | "briefing"
    task_goal: str           # one actionable sentence
    context: str             # extra context extracted from the message
    checklist: list[ChecklistItem]
    sources: list[str] = field(default_factory=list)  # explicit sources from the user message


# ---------------------------------------------------------------------------
# Canonical checklist templates  (per CLAUDE.md — ids/labels are fixed)
# ---------------------------------------------------------------------------

CHECKLIST_TEMPLATES: dict[str, list[ChecklistItem]] = {
    "coding": [
        ChecklistItem("search_codebase",  "Search codebase for relevant context",  "pending"),
        ChecklistItem("plan_approach",    "Plan the implementation approach",        "pending"),
        ChecklistItem("write_code",       "Write the code",                          "pending"),
        ChecklistItem("qa_check",         "Run QA and tests",                        "pending"),
        ChecklistItem("deployment_check", "Verify deployment readiness",             "pending"),
    ],
    "docs": [
        ChecklistItem("fetch_notion",     "Fetch relevant Notion pages",             "pending"),
        ChecklistItem("fetch_confluence", "Fetch relevant Confluence pages",         "pending"),
        ChecklistItem("fetch_slack",      "Pull relevant Slack threads",             "pending"),
        ChecklistItem("fetch_email",      "Pull relevant email threads",             "pending"),
        ChecklistItem("connect_dots",     "Synthesise across all sources",           "pending"),
        ChecklistItem("present_summary",  "Format and return summary",               "pending"),
    ],
    "search": [
        ChecklistItem("classify_query",   "Understand what is being asked",          "pending"),
        ChecklistItem("fan_out",          "Search across Notion, Confluence, Slack simultaneously", "pending"),
        ChecklistItem("rank_results",     "Rank and deduplicate",                    "pending"),
        ChecklistItem("synthesise",       "Combine into one coherent answer",        "pending"),
    ],
    "comms": [
        ChecklistItem("scan_gmail",       "Find unread / stale email threads",       "pending"),
        ChecklistItem("scan_slack",       "Find unanswered Slack messages",          "pending"),
        ChecklistItem("flag_urgent",      "Identify what needs a reply today",       "pending"),
        ChecklistItem("draft_replies",    "Draft contextual replies",                "pending"),
        ChecklistItem("await_approval",   "Present drafts to user for approval before sending", "pending"),
    ],
    "briefing": [
        ChecklistItem("run_comms",        "Run the comms worker",                    "pending"),
        ChecklistItem("run_docs",         "Run the docs worker",                     "pending"),
        ChecklistItem("run_coding",       "Check any pending coding tasks",          "pending"),
        ChecklistItem("compile_briefing", "Compile all results into morning summary","pending"),
        ChecklistItem("save_to_db",       "Persist to BriefingResult table",         "pending"),
    ],
}

VALID_INTENTS = frozenset(CHECKLIST_TEMPLATES.keys())

# ---------------------------------------------------------------------------
# System prompt  (verbatim from CLAUDE.md + embedded templates for precision)
# ---------------------------------------------------------------------------

def _build_system_prompt() -> str:
    templates_json = json.dumps(
        {
            intent: [asdict(item) for item in items]
            for intent, items in CHECKLIST_TEMPLATES.items()
        },
        indent=2,
    )
    return f"""You are the orchestrator of an AI workspace operating system.

Given a user message, you must return a JSON object with this exact shape:
{{
  "intent": "<coding|docs|search|comms|briefing>",
  "task_goal": "<one sentence describing what needs to be done>",
  "context": "<any relevant context extracted from the message>",
  "sources": ["<only sources the user explicitly mentioned>"],
  "checklist": [
    {{"id": "<snake_case_id>", "label": "<human label>", "status": "pending"}}
  ]
}}

Rules:
- intent must be exactly one of: coding, docs, search, comms, briefing
- checklist must match the template for the classified intent exactly (copy it verbatim)
- task_goal must be specific and actionable, not vague
- Return only valid JSON — no preamble, no markdown, no explanation

## Intent definitions

**coding** — User wants to write, fix, review, refactor, or deploy code.
  Examples: "implement X feature", "fix this bug", "write tests for Y", "review my PR", "deploy the app"

**docs** — User wants a knowledge summary or deep-dive from documentation sources (Notion, Confluence, Slack threads, email).
  Examples: "summarise the docs for X", "what does the onboarding doc say", "find docs about the auth system"

**search** — User wants to find specific information scattered across the org (Notion, Confluence, Slack, Gmail, GitHub).
  Examples: "find anything about project X", "search for the API design doc", "look up discussions about Y"

**comms** — User wants to manage and act on communications: emails, Slack messages, GitHub issues/PRs, or notifications needing attention.
  Examples: "check my emails", "what needs a reply", "list my github issues", "check my inbox and github", "what issues are open in my repo"
  KEY RULE: Any request involving BOTH email/Slack AND GitHub issues/PRs → use **comms**.

**briefing** — User wants a comprehensive daily summary of everything.
  Examples: "morning briefing", "daily summary", "what happened while I was away", "catch me up"

## Disambiguation rules

- "check emails AND github issues / PRs" → **comms**
- "find information about X in GitHub" → **search**
- "what issues are assigned to me / open in my repo" → **comms**
- "explain this code / what does this module do" → **docs**
- "implement / fix / refactor / write tests" → **coding**
- "morning briefing / daily summary" → **briefing**

## Sources extraction rules

sources is an array of data sources the user **explicitly mentioned** or clearly needs.
Valid values: gmail, slack, github, notion, confluence, calendar

- "check my emails" → ["gmail"]
- "check my emails and github" → ["gmail", "github"]
- "check my slack" → ["slack"]
- "check my inbox and github issues" → ["gmail", "github"]
- "search for X" (no specific source named) → [] (worker uses all available)
- "morning briefing" / intent=briefing → [] (all sources)
- "check my calendar" → ["calendar"]
- Slack is only included if user explicitly mentions Slack
- Do NOT add sources the user did not mention

Checklist templates (use these verbatim — do not invent new ids or labels):
{templates_json}"""


SYSTEM_PROMPT = _build_system_prompt()

EVALUATE_SYSTEM_PROMPT = """You are evaluating whether checklist items for a task have been addressed.

Given a task_goal and a list of checklist items, return a JSON object:
{
  "passed": ["<item_id>", ...],
  "failed": ["<item_id>", ...]
}

Rules:
- Evaluate each item against the task_goal description
- An item "passes" if the task_goal implies it would be completed
- An item "fails" if it is unclear or unlikely to be addressed
- Return only valid JSON — no preamble, no markdown"""


# ---------------------------------------------------------------------------
# SSE helpers
# ---------------------------------------------------------------------------

def _sse(event: str, data: dict) -> str:
    """Format a single SSE frame."""
    return f"event: {event}\ndata: {json.dumps(data)}\n\n"


# ---------------------------------------------------------------------------
# Intent classification
# ---------------------------------------------------------------------------

async def classify_intent(message: str) -> TaskDefinition:
    """
    Call Claude to classify the user message and generate a TaskDefinition.

    Uses a non-streaming call so the full JSON is available at once.
    Strips markdown code fences from the response before parsing.
    Falls back to CHECKLIST_TEMPLATES if Claude's checklist IDs deviate.
    """
    if not ANTHROPIC_API_KEY:
        raise ValueError("ANTHROPIC_API_KEY is not configured.")

    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

    response = await client.messages.create(
        model=MODEL,
        max_tokens=1024,
        system=SYSTEM_PROMPT,
        messages=[{"role": "user", "content": message}],
    )

    raw = response.content[0].text.strip()
    logger.debug("classify_intent raw response: %s", raw[:500])

    # Strip optional markdown code fences (```json ... ``` or ``` ... ```)
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)
    raw = raw.strip()

    try:
        data = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ValueError(f"Orchestrator returned invalid JSON: {exc}\nRaw: {raw[:300]}") from exc

    intent = data.get("intent", "").lower()
    if intent not in VALID_INTENTS:
        logger.warning("classify_intent got unknown intent %r — defaulting to 'search'", intent)
        intent = "search"

    # Parse checklist — fall back to canonical template if IDs don't match
    raw_checklist = data.get("checklist", [])
    template = CHECKLIST_TEMPLATES[intent]
    template_ids = {item.id for item in template}
    returned_ids = {item.get("id") for item in raw_checklist}

    if returned_ids == template_ids:
        checklist = [
            ChecklistItem(
                id=item["id"],
                label=item.get("label", ""),
                status=item.get("status", "pending"),
            )
            for item in raw_checklist
        ]
        # Preserve canonical order
        id_to_item = {c.id: c for c in checklist}
        checklist = [id_to_item[t.id] for t in template if t.id in id_to_item]
    else:
        logger.warning(
            "classify_intent checklist IDs %s don't match template %s — using template",
            returned_ids, template_ids,
        )
        checklist = [ChecklistItem(i.id, i.label, "pending") for i in template]

    # Parse sources — validate against known values, ignore unknown entries
    _valid_sources = {"gmail", "slack", "github", "notion", "confluence", "calendar"}
    raw_sources = data.get("sources", [])
    sources = [s for s in raw_sources if isinstance(s, str) and s in _valid_sources]

    task = TaskDefinition(
        intent=intent,
        task_goal=data.get("task_goal", "Complete the requested task."),
        context=data.get("context", ""),
        checklist=checklist,
        sources=sources,
    )
    logger.info(
        "classify_intent intent=%s sources=%s goal=%r",
        task.intent, task.sources, task.task_goal[:80],
    )
    return task


# ---------------------------------------------------------------------------
# Worker routing  (each branch filled in as workers are implemented)
# ---------------------------------------------------------------------------

async def _route_to_worker(
    task: TaskDefinition,
    session: Session,
) -> AsyncGenerator[str, None]:
    """
    Dispatch to the appropriate worker by intent and forward all SSE events.

    Workers are imported lazily to avoid circular imports. As each worker
    is implemented (steps 8-11), its import is uncommented and the stub
    branch removed.
    """
    # ── Implemented workers ────────────────────────────────────────────────
    from backend.workers.search import SearchWorker   # step 8
    from backend.workers.comms  import CommsWorker   # step 9
    from backend.workers.docs   import DocsWorker    # step 10
    from backend.workers.coding import CodingWorker  # step 11

    worker_map: dict = {
        "search":  SearchWorker,
        "comms":   CommsWorker,
        "docs":    DocsWorker,
        "coding":  CodingWorker,
    }

    worker_class = worker_map.get(task.intent)

    if worker_class is not None:
        worker = worker_class(task, session)
        async for event in worker.run():
            yield event
        return

    # ── Stub for unimplemented intents ─────────────────────────────────────
    for item in task.checklist:
        yield _sse("checklist", {"id": item.id, "label": item.label, "status": "in_progress"})
    for item in task.checklist:
        yield _sse("checklist", {"id": item.id, "label": item.label, "status": "done"})

    yield _sse("text", {
        "content": (
            f"Task classified as **{task.intent}**.\n\n"
            f"**Goal:** {task.task_goal}\n\n"
            f"Worker for `{task.intent}` is not yet implemented. "
            f"Steps 8–11 will replace this stub."
        ),
    })


# ---------------------------------------------------------------------------
# Main orchestrate generator  (consumed by /chat StreamingResponse)
# ---------------------------------------------------------------------------

async def orchestrate(
    message: str,
    session: Session,
) -> AsyncGenerator[str, None]:
    """
    Full SSE stream for a single /chat request.

    Yields properly formatted SSE event strings:
      event: status         — classification started/done
      event: task_definition — full TaskDefinition + DB id
      event: checklist       — individual step status updates
      event: text            — response text chunks
      event: error           — on failure
      event: done            — terminal, always emitted
    """
    history: TaskHistory | None = None

    try:
        # 1. Signal classification start
        yield _sse("status", {"phase": "classifying", "message": "Classifying your request…"})

        # 2. Classify intent
        task = await classify_intent(message)

        # 3. Persist to TaskHistory
        history = TaskHistory(
            intent=task.intent,
            task_goal=task.task_goal,
            context=task.context,
            status="in_progress",
        )
        session.add(history)
        session.commit()
        session.refresh(history)

        # 4. Emit full task definition (includes DB id so frontend can track)
        yield _sse("task_definition", {
            "db_id": history.id,
            "intent": task.intent,
            "task_goal": task.task_goal,
            "context": task.context,
            "sources": task.sources,
            "checklist": [asdict(item) for item in task.checklist],
        })

        # 5. Route to worker — yields checklist + text events
        async for event in _route_to_worker(task, session):
            yield event

        # 6. Mark task complete in DB
        history.status = "done"
        history.completed_at = datetime.utcnow()
        session.add(history)
        session.commit()

    except Exception as exc:
        logger.error("orchestrate error: %s", exc, exc_info=True)
        yield _sse("error", {"message": str(exc)})

        if history is not None:
            try:
                history.status = "error"
                history.error = str(exc)
                session.add(history)
                session.commit()
            except Exception:
                pass

    finally:
        yield _sse("done", {})


# ---------------------------------------------------------------------------
# Checklist evaluation  (used by /evaluate endpoint)
# ---------------------------------------------------------------------------

async def evaluate_task(task_goal: str, checklist: list[dict]) -> dict:
    """
    Ask Claude to evaluate which checklist items are addressed by the task_goal.

    Returns {"evaluated": True, "passed": [...ids], "failed": [...ids]}.
    """
    if not ANTHROPIC_API_KEY:
        return {"evaluated": False, "passed": [], "failed": []}

    client = anthropic.AsyncAnthropic(api_key=ANTHROPIC_API_KEY)

    user_msg = json.dumps({"task_goal": task_goal, "checklist": checklist})

    response = await client.messages.create(
        model=MODEL,
        max_tokens=512,
        system=EVALUATE_SYSTEM_PROMPT,
        messages=[{"role": "user", "content": user_msg}],
    )

    raw = response.content[0].text.strip()
    raw = re.sub(r"^```(?:json)?\s*", "", raw)
    raw = re.sub(r"\s*```$", "", raw)

    try:
        result = json.loads(raw)
        return {
            "evaluated": True,
            "passed": result.get("passed", []),
            "failed": result.get("failed", []),
        }
    except json.JSONDecodeError as exc:
        logger.error("evaluate_task JSON parse error: %s", exc)
        return {"evaluated": False, "passed": [], "failed": []}
