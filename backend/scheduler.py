"""
APScheduler integration — job registry, morning briefing, and public API
for main.py to wire into the FastAPI lifespan and schedule routes.

Public API:
  start_scheduler()           — start APScheduler + load DB jobs (call in lifespan startup)
  stop_scheduler()            — graceful shutdown (call in lifespan shutdown)
  register_job(job)           — add a ScheduledJob to APScheduler
  unregister_job(job_id)      — remove a ScheduledJob from APScheduler

The morning briefing runs daily at 07:00 UTC and is always registered.
User-defined schedules are persisted in ScheduledJob and loaded on startup.
"""

import json
import logging
from datetime import datetime
from typing import Any

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger
from sqlmodel import Session, select

from backend.models import BriefingResult, ScheduledJob

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Scheduler singleton
# ---------------------------------------------------------------------------

_scheduler = AsyncIOScheduler(timezone="UTC")

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

_MORNING_BRIEFING_JOB_ID = "morning_briefing"
_MORNING_BRIEFING_CRON   = "0 7 * * *"

_DEFAULT_GOALS: dict[str, str] = {
    "briefing": "Run the morning briefing — scan comms, fetch docs, compile summary.",
    "comms":    "Scan inbox and Slack for messages that need a reply.",
    "docs":     "Fetch and summarise recent documentation updates.",
    "search":   "Run a scheduled search sweep across all knowledge sources.",
    "coding":   "Check for pending coding tasks and propose next steps.",
}


def _apscheduler_id(job_id: int) -> str:
    """Map a DB ScheduledJob.id to an APScheduler job id string."""
    return f"db_job_{job_id}"


# ---------------------------------------------------------------------------
# Worker drain helper
# ---------------------------------------------------------------------------

async def _drain_worker(worker: Any) -> tuple[str, str | None]:
    """
    Consume a worker's async-generator run() to completion.

    Returns (summary, error) extracted from the terminal 'result' SSE event.
    Safe to call even if the worker raises — returns ("", error_message).
    """
    from backend.workers.base import _parse_sse

    summary = ""
    error: str | None = None

    try:
        async for event in worker.run():
            etype, data = _parse_sse(event)
            if etype == "result":
                summary = data.get("summary", "")
                error   = data.get("error")
    except Exception as exc:
        logger.error("_drain_worker exception: %s", exc, exc_info=True)
        error = str(exc)

    return summary, error


# ---------------------------------------------------------------------------
# Morning briefing job
# ---------------------------------------------------------------------------

async def _run_morning_briefing() -> None:
    """
    Daily scheduled briefing job (07:00 UTC).

    Runs CommsWorker + DocsWorker, compiles their summaries, and saves the
    result to the BriefingResult table.  Never raises — all errors are logged
    and included in the briefing summary.

    Checklist mapping:
      run_comms        → CommsWorker
      run_docs         → DocsWorker
      compile_briefing → build full_summary string
      save_to_db       → persist BriefingResult
    """
    from backend.database import engine
    from backend.orchestrator import ChecklistItem, TaskDefinition, CHECKLIST_TEMPLATES
    from backend.workers.comms import CommsWorker
    from backend.workers.docs  import DocsWorker

    logger.info("Morning briefing job starting at %s UTC", datetime.utcnow().isoformat())

    comms_summary = ""
    docs_summary  = ""
    errors: list[str] = []

    with Session(engine) as session:

        # ── run_comms ────────────────────────────────────────────────────────
        comms_task = TaskDefinition(
            intent="comms",
            task_goal="Scan for unread emails and Slack messages that need a reply today.",
            context="Morning briefing — automated scan",
            checklist=[
                ChecklistItem(i.id, i.label, "pending")
                for i in CHECKLIST_TEMPLATES["comms"]
            ],
        )
        comms_summary, comms_error = await _drain_worker(CommsWorker(comms_task, session))
        if comms_error:
            errors.append(f"comms: {comms_error}")
            logger.warning("Morning briefing comms error: %s", comms_error)

        # ── run_docs ─────────────────────────────────────────────────────────
        docs_task = TaskDefinition(
            intent="docs",
            task_goal="Fetch and summarise recent documentation updates across all sources.",
            context="Morning briefing — documentation sweep",
            checklist=[
                ChecklistItem(i.id, i.label, "pending")
                for i in CHECKLIST_TEMPLATES["docs"]
            ],
        )
        docs_summary, docs_error = await _drain_worker(DocsWorker(docs_task, session))
        if docs_error:
            errors.append(f"docs: {docs_error}")
            logger.warning("Morning briefing docs error: %s", docs_error)

        # ── compile_briefing ─────────────────────────────────────────────────
        sections: list[str] = []
        if comms_summary:
            sections.append(f"## Communications\n\n{comms_summary}")
        if docs_summary:
            sections.append(f"## Documentation\n\n{docs_summary}")

        full_summary = "\n\n---\n\n".join(sections) if sections else (
            "No content was fetched during the morning briefing."
        )
        if errors:
            full_summary += (
                f"\n\n**Errors encountered during briefing:** {'; '.join(errors)}"
            )

        # ── save_to_db ────────────────────────────────────────────────────────
        raw_data = {
            "comms_summary": comms_summary,
            "docs_summary":  docs_summary,
            "errors":        errors,
            "generated_at":  datetime.utcnow().isoformat(),
        }
        briefing = BriefingResult(
            summary=full_summary,
            raw_json=json.dumps(raw_data),
        )
        session.add(briefing)
        session.commit()
        session.refresh(briefing)
        logger.info(
            "Morning briefing saved: id=%d summary_len=%d errors=%d",
            briefing.id, len(full_summary), len(errors),
        )


# ---------------------------------------------------------------------------
# Generic worker job factory
# ---------------------------------------------------------------------------

def _get_worker_map() -> dict[str, Any]:
    """Lazily import workers to avoid circular imports at module load time."""
    from backend.workers.search import SearchWorker
    from backend.workers.comms  import CommsWorker
    from backend.workers.docs   import DocsWorker
    from backend.workers.coding import CodingWorker

    return {
        "search":  SearchWorker,
        "comms":   CommsWorker,
        "docs":    DocsWorker,
        "coding":  CodingWorker,
    }


def _make_worker_job(worker_type: str, task_goal: str, job_id: int):
    """
    Return an async job function that runs the given worker type with task_goal.
    Writes a TaskHistory entry and updates ScheduledJob last-run fields.
    """
    async def _job() -> None:
        from backend.database import engine
        from backend.models import TaskHistory
        from backend.orchestrator import ChecklistItem, TaskDefinition, CHECKLIST_TEMPLATES

        if worker_type not in CHECKLIST_TEMPLATES:
            logger.warning("_make_worker_job: unknown worker_type=%r", worker_type)
            return

        worker_map = _get_worker_map()
        worker_class = worker_map.get(worker_type)
        if worker_class is None:
            logger.warning("_make_worker_job: no worker class for type=%r", worker_type)
            return

        with Session(engine) as session:
            # Create TaskHistory entry so the run is visible in the Tasks tab
            history = TaskHistory(
                intent=worker_type,
                task_goal=task_goal,
                context="Scheduled job — automated run",
                status="in_progress",
            )
            session.add(history)
            session.commit()
            session.refresh(history)

            task = TaskDefinition(
                intent=worker_type,
                task_goal=task_goal,
                context="Scheduled job — automated run",
                checklist=[
                    ChecklistItem(i.id, i.label, "pending")
                    for i in CHECKLIST_TEMPLATES[worker_type]
                ],
            )
            summary, error = await _drain_worker(worker_class(task, session))

            ran_at = datetime.utcnow()
            status = "error" if error else "success"

            # Update TaskHistory
            history.status = "error" if error else "done"
            history.completed_at = ran_at
            history.result_summary = summary[:500] if summary else None
            history.error = error
            session.add(history)

            # Update ScheduledJob last-run fields
            job_row = session.get(ScheduledJob, job_id)
            if job_row:
                job_row.last_run_at = ran_at
                job_row.last_run_status = status
                job_row.last_run_summary = summary[:500] if summary else (error or "")
                session.add(job_row)

            session.commit()

            if error:
                logger.warning("Scheduled %s job (id=%d) error: %s", worker_type, job_id, error)
            else:
                logger.info(
                    "Scheduled %s job (id=%d) completed, summary_len=%d",
                    worker_type, job_id, len(summary),
                )

    _job.__name__ = f"scheduled_{worker_type}"
    return _job


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def register_job(job: ScheduledJob) -> None:
    """
    Register a ScheduledJob with APScheduler using its stored cron expression.

    Safe to call before or after the scheduler is started.
    Invalid cron expressions are logged and skipped — they do not raise.
    Already-registered jobs are silently skipped.
    """
    aps_id = _apscheduler_id(job.id)

    if _scheduler.get_job(aps_id):
        logger.debug("register_job: job %s already registered, skipping", aps_id)
        return

    try:
        trigger = CronTrigger.from_crontab(job.cron_expr, timezone="UTC")
    except (ValueError, KeyError) as exc:
        logger.error(
            "register_job: invalid cron_expr %r for job id=%d: %s",
            job.cron_expr, job.id, exc,
        )
        return

    goal = job.custom_goal or _DEFAULT_GOALS.get(job.worker_type, f"Scheduled {job.worker_type} task")

    if job.worker_type == "briefing":
        func = _run_morning_briefing
    else:
        func = _make_worker_job(job.worker_type, goal, job.id)

    _scheduler.add_job(func, trigger, id=aps_id, replace_existing=True)
    logger.info(
        "register_job: registered worker_type=%s cron=%r as %s",
        job.worker_type, job.cron_expr, aps_id,
    )


def unregister_job(job_id: int) -> None:
    """
    Remove a scheduled job from APScheduler by its DB id.

    Safe to call even if the job is not registered.
    """
    aps_id = _apscheduler_id(job_id)
    if _scheduler.get_job(aps_id):
        _scheduler.remove_job(aps_id)
        logger.info("unregister_job: removed %s", aps_id)
    else:
        logger.debug("unregister_job: %s not found in scheduler (already removed?)", aps_id)


def start_scheduler() -> None:
    """
    Start APScheduler and load all active scheduled jobs from the database.

    Registers the fixed morning briefing job (07:00 UTC) plus any user-defined
    jobs that are active in the ScheduledJob table.

    Must be called from within an async context (e.g. FastAPI lifespan) so that
    AsyncIOScheduler can attach to the running event loop.
    """
    if _scheduler.running:
        logger.debug("start_scheduler: scheduler already running")
        return

    from backend.database import engine

    # Fixed morning briefing — always present
    if not _scheduler.get_job(_MORNING_BRIEFING_JOB_ID):
        _scheduler.add_job(
            _run_morning_briefing,
            CronTrigger.from_crontab(_MORNING_BRIEFING_CRON, timezone="UTC"),
            id=_MORNING_BRIEFING_JOB_ID,
            replace_existing=True,
        )
        logger.info(
            "start_scheduler: morning briefing registered at %s UTC",
            _MORNING_BRIEFING_CRON,
        )

    # Load user-defined jobs from DB
    with Session(engine) as session:
        active_jobs = session.exec(
            select(ScheduledJob).where(ScheduledJob.is_active == True)
        ).all()
        for job in active_jobs:
            register_job(job)
        logger.info(
            "start_scheduler: loaded %d user-defined job(s) from DB",
            len(active_jobs),
        )

    _scheduler.start()
    logger.info(
        "start_scheduler: APScheduler started with %d total job(s)",
        len(_scheduler.get_jobs()),
    )


def stop_scheduler() -> None:
    """Gracefully shut down APScheduler. Safe to call if not running."""
    if _scheduler.running:
        _scheduler.shutdown(wait=False)
        logger.info("stop_scheduler: APScheduler stopped")
    else:
        logger.debug("stop_scheduler: scheduler was not running")


def get_runnable_job(job: ScheduledJob):
    """
    Return the async callable for job without touching the cron schedule.
    Used by POST /schedule/{job_id}/run to fire a job on demand.
    """
    if job.worker_type == "briefing":
        return _run_morning_briefing
    goal = job.custom_goal or _DEFAULT_GOALS.get(job.worker_type, f"Scheduled {job.worker_type} task")
    return _make_worker_job(job.worker_type, goal, job.id)
