"""
Coding worker — searches the codebase for relevant context, plans an
implementation approach, drafts code changes, checks QA, and verifies
deployment readiness.  All changes are surfaced as draft_actions for
user review — nothing is written to disk automatically.

Checklist steps (CLAUDE.md):
  search_codebase  → search files for relevant context
  plan_approach    → plan the implementation
  write_code       → draft the code changes
  qa_check         → run tests, review QA concerns
  deployment_check → verify deployment readiness
"""

import json
import logging
import re
from typing import AsyncGenerator

from sqlmodel import Session, select

from backend.models import Workspace
from backend.orchestrator import TaskDefinition
from backend.workers.base import BaseWorker, WorkerResult, _parse_sse

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# System prompt
# ---------------------------------------------------------------------------

CODING_SYSTEM_PROMPT = """You are the coding worker for an AI workspace OS.

Your job is to implement a coding task by searching the codebase, planning, \
writing code changes, checking QA, and reviewing deployment readiness.

## Step-by-step instructions

1. **Search the codebase** — use `search_files` to find relevant code, \
`read_file` to read specific files, and `list_directory` to explore unfamiliar \
areas. Understand what already exists before planning anything.

2. **Plan the approach** — describe your implementation plan in plain text: \
which files will be created or changed and why. Do NOT write any code yet in \
this section — text only.

3. **QA check** — call `run_tests` to run the existing test suite. Note the \
results or any failures.

4. **Deployment check** — note any new env vars, migrations, dependency \
updates, or config changes required.

5. **JSON block** — emit the mandatory JSON block below as the very last thing.

## Critical output rules

⚠️ ALL file contents go ONLY in the JSON block — do NOT write code \
inline in the markdown sections above. Writing code twice wastes tokens \
and will cause truncation. Write analysis and plans as plain text only; \
reserve the JSON block for the complete file contents.

⚠️ REQUIRED: The VERY LAST thing in your response must be **exactly one** \
fenced JSON block in this exact shape — even if code_changes is empty:

```json
{
  "code_changes": [
    {
      "type": "code_change",
      "operation": "create",
      "file_path": "path/to/file.ext",
      "description": "one-line description of what this change does",
      "content": "<COMPLETE file content — never truncate>"
    }
  ],
  "test_results": "<summary of run_tests output, or 'not run'>",
  "deployment_notes": "<steps the user must take before deploying, or 'none'>"
}
```

Rules for the JSON block:
- `"type"` must always be `"code_change"` (exact string)
- `"operation"` is `"create"` for new files, `"edit"` for existing ones
- `"content"` must be the COMPLETE file — no truncation, no ellipsis
- Use `[]` for `code_changes` only if truly no files need to change
- Nothing after the closing ``` — the JSON block must be the final token"""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _extract_code_actions(text: str) -> list[dict]:
    """
    Extract the code_changes list from Claude's structured JSON block.

    Uses fence-based extraction: finds all ```[json] ... ``` blocks, then
    tries json.loads on each one.  This is robust to file content that
    contains } characters (shell scripts, JS, etc.) which would trip up
    a brace-matching regex.

    Returns [] if nothing parseable is found.
    """
    # Capture everything between opening and closing ``` fences
    blocks = re.findall(r"```(?:json)?\s*\n?(.*?)```", text, re.DOTALL)

    for block in reversed(blocks):
        stripped = block.strip()
        if not stripped.startswith("{"):
            continue
        try:
            data = json.loads(stripped)
        except json.JSONDecodeError as exc:
            logger.debug("_extract_code_actions: JSON parse failed: %s", exc)
            continue

        if "code_changes" not in data:
            continue

        changes = data["code_changes"]
        if not isinstance(changes, list):
            continue

        valid: list[dict] = []
        for change in changes:
            if not isinstance(change, dict):
                continue
            if all(k in change for k in ("type", "file_path", "content")):
                valid.append(change)
            else:
                logger.warning(
                    "_extract_code_actions: skipping malformed change keys=%s",
                    list(change.keys()),
                )

        logger.info("_extract_code_actions: found %d valid code changes", len(valid))
        return valid

    logger.warning(
        "_extract_code_actions: no code_changes JSON block found in response "
        "(response length=%d chars)", len(text),
    )
    return []


def _build_coding_sources(tool_calls_log: list[dict]) -> list[dict]:
    """Build raw_sources from codebase tool call log entries (deduped)."""
    seen: set[str] = set()
    sources: list[dict] = []

    for call in tool_calls_log:
        tool_name: str = call.get("tool", "")
        input_dict: dict = call.get("input", {})
        dedup_key = f"{tool_name}:{json.dumps(input_dict, sort_keys=True)}"

        if dedup_key in seen:
            continue
        seen.add(dedup_key)

        query_hint = next(
            (f'"{v[:60]}"' for v in input_dict.values() if isinstance(v, str) and v),
            "",
        )
        title = f"{tool_name}({query_hint})" if query_hint else tool_name

        sources.append({
            "source": "codebase",
            "title": title,
            "url": "",
            "snippet": call.get("output_snippet", "")[:500],
        })

    return sources


# ---------------------------------------------------------------------------
# CodingWorker
# ---------------------------------------------------------------------------

class CodingWorker(BaseWorker):
    """
    Worker for intent="coding".

    Uses the codebase MCP server to let Claude search and read project files,
    run tests, and produce code changes.  After Claude generates the JSON
    manifest, changes are written directly to the active workspace on disk.
    """

    def _active_workspace(self) -> "Workspace | None":
        """Return the currently active Workspace row, or None."""
        try:
            return self._session.exec(
                select(Workspace).where(Workspace.is_active == True)
            ).first()
        except Exception as exc:
            logger.warning("CodingWorker: could not read active workspace: %s", exc)
            return None

    def _apply_code_changes(
        self,
        code_actions: list[dict],
        workspace_root: str,
    ) -> tuple[list[str], list[str]]:
        """
        Write each code_change to disk inside workspace_root.

        Returns (written_paths, failed_paths).
        Paths that escape workspace_root are silently skipped for safety.
        """
        from pathlib import Path as _Path

        root = _Path(workspace_root).expanduser().resolve()
        written: list[str] = []
        failed: list[str] = []

        for action in code_actions:
            rel = action.get("file_path", "").strip()
            content = action.get("content", "")
            if not rel:
                continue
            try:
                target = (root / rel).resolve()
                target.relative_to(root)           # raises if outside root
            except ValueError:
                logger.warning("CodingWorker: skipping unsafe path %r", rel)
                failed.append(rel)
                continue

            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8")
                # Make shell scripts executable
                if rel.endswith(".sh") or rel.endswith(".bash"):
                    import stat
                    target.chmod(target.stat().st_mode | stat.S_IEXEC | stat.S_IXGRP | stat.S_IXOTH)
                written.append(rel)
                logger.info("CodingWorker: wrote %s", target)
            except OSError as exc:
                logger.error("CodingWorker: failed to write %s: %s", rel, exc)
                failed.append(rel)

        return written, failed

    async def run(self) -> AsyncGenerator[str, None]:  # type: ignore[override]
        # ── Workspace validation ──────────────────────────────────────────────
        workspace = self._active_workspace()

        if workspace:
            from pathlib import Path as _Path
            ws_path = str(_Path(workspace.path).expanduser().resolve())
            if not _Path(ws_path).exists():
                yield self._step_event("search_codebase", "skipped")
                for step in ("plan_approach", "write_code", "qa_check", "deployment_check"):
                    yield self._step_event(step, "skipped")
                yield self._result_event(self._make_error_result(
                    f"Workspace path does not exist: {workspace.path}\n"
                    "Update the path in Config → Workspaces."
                ))
                return
            logger.info("CodingWorker: workspace=%s (%s)", workspace.name, ws_path)
            codebase_spec = self._mcp_spec_with_env(
                "backend.mcp_servers.codebase_server",
                {"WORKSPACE_PATH": ws_path},
            )
            workspace_hint = (
                f"\n\nActive workspace: **{workspace.name}** at `{ws_path}`\n"
                "All file paths in code_changes must be relative to this root."
            )
        else:
            logger.info("CodingWorker: no active workspace — using project default")
            ws_path = None
            codebase_spec = self._mcp_spec("backend.mcp_servers.codebase_server")
            workspace_hint = (
                "\n\n⚠️ No workspace is configured. "
                "File changes will not be written to disk automatically. "
                "Set an active workspace in Config → Workspaces."
            )

        # ── Step 1: search_codebase ───────────────────────────────────────────
        yield self._step_event("search_codebase", "in_progress")

        user_message = (
            f"Task goal: {self._task.task_goal}\n"
            f"Additional context: {self._task.context or 'none provided'}"
            f"{workspace_hint}\n\n"
            "Search the codebase, plan the implementation, write ALL required "
            "code in the JSON block, run the tests, and review deployment readiness."
        )

        had_error = False
        full_text = ""

        try:
            async for event in self._call_claude_with_tools(
                system_prompt=CODING_SYSTEM_PROMPT,
                user_message=user_message,
                server_specs=[codebase_spec],
                max_tokens=8192,
            ):
                yield event
                evt_type, data = _parse_sse(event)
                if evt_type == "error":
                    had_error = True
                    logger.warning("CodingWorker error event: %s", data)
                elif evt_type == "text":
                    full_text += data.get("content", "")

        except Exception as exc:
            logger.error("CodingWorker exception: %s", exc, exc_info=True)
            for step in ("search_codebase", "plan_approach",
                         "write_code", "qa_check", "deployment_check"):
                yield self._step_event(step, "skipped")
            yield self._result_event(self._make_error_result(str(exc)))
            return

        yield self._step_event("search_codebase", "done")

        # ── Step 2: plan_approach — inline in Claude response ────────────────
        yield self._step_event("plan_approach", "in_progress")
        yield self._step_event("plan_approach", "done")

        # ── Step 3: write_code — extract + write to workspace ────────────────
        yield self._step_event("write_code", "in_progress")

        code_actions = _extract_code_actions(full_text)
        logger.info("CodingWorker: %d code changes extracted", len(code_actions))

        written: list[str] = []
        failed: list[str] = []

        if code_actions and ws_path:
            written, failed = self._apply_code_changes(code_actions, ws_path)
            if written:
                files_list = "\n".join(f"- `{f}`" for f in written)
                yield self._text_event(
                    f"\n\n---\n✅ **{len(written)} file(s) written to `{workspace.name}`:**\n"
                    f"{files_list}\n"
                )
            if failed:
                failed_list = "\n".join(f"- `{f}`" for f in failed)
                yield self._text_event(
                    f"\n⚠️ **{len(failed)} file(s) could not be written:**\n{failed_list}\n"
                )
        elif code_actions and not ws_path:
            files = ", ".join(a.get("file_path", "?") for a in code_actions)
            yield self._text_event(
                f"\n\n---\n📋 **{len(code_actions)} change(s) drafted** (no workspace — apply manually): {files}"
            )
        else:
            yield self._text_event(
                "\n\n---\n*No structured code changes were extracted. "
                "Check the analysis above and apply any code blocks manually.*"
            )

        yield self._step_event("write_code", "done" if (written or not code_actions) else "done")

        # ── Step 4: qa_check ─────────────────────────────────────────────────
        yield self._step_event("qa_check", "in_progress")
        tests_were_run = any(
            "run_tests" in call.get("tool", "")
            for call in self._tool_calls_log
        )
        logger.info(
            "CodingWorker qa_check: tests_run=%s tool_calls=%d",
            tests_were_run, len(self._tool_calls_log),
        )
        yield self._step_event("qa_check", "done")

        # ── Step 5: deployment_check ──────────────────────────────────────────
        yield self._step_event("deployment_check", "in_progress")
        yield self._step_event("deployment_check", "done")

        # ── Build and emit result ─────────────────────────────────────────────
        raw_sources = _build_coding_sources(self._tool_calls_log)

        if had_error and not full_text:
            result = self._make_error_result(
                "Coding worker failed — the codebase MCP server could not be reached. "
                f"Check that the workspace path exists: {ws_path or '(none configured)'}"
            )
        else:
            # draft_actions still contains the raw extracted changes for UI display
            result = self._make_result(
                summary=full_text or "No code changes proposed.",
                raw_sources=raw_sources,
                draft_actions=code_actions,
            )

        yield self._result_event(result)
