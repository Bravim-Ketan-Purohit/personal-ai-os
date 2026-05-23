"""
Codebase MCP server — exposes tools for reading and searching the project
source code, listing directories, and running the test suite.

Run standalone: python -m backend.mcp_servers.codebase_server

Tools:
  search_files    — regex search across project files
  read_file       — read a single file (sandboxed to project root)
  list_directory  — list files and subdirectories
  run_tests       — execute pytest and return output
"""

import logging
import os
import re
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv
from mcp.server.fastmcp import FastMCP

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

mcp = FastMCP("codebase")

# WORKSPACE_PATH env var lets the coding worker point this server at any codebase.
# Falls back to the mcp-project root when not set (local dev / tests).
_default_root = Path(__file__).parent.parent.parent.resolve()
_ROOT = Path(os.getenv("WORKSPACE_PATH", str(_default_root))).expanduser().resolve()
logger.info("codebase_server: workspace root = %s", _ROOT)

# Directories that are never searched or listed
_EXCLUDE_DIRS: frozenset[str] = frozenset({
    ".venv", "__pycache__", ".git", "node_modules",
    ".pytest_cache", ".ruff_cache", "dist", "build",
    "*.egg-info",
})

_MAX_MATCHES = 60       # cap on search_files results
_MAX_FILE_LINES = 300   # cap on read_file output


def _is_excluded(path: Path) -> bool:
    """Return True if any component of path is in the exclusion list."""
    return any(part in _EXCLUDE_DIRS for part in path.parts)


def _resolve_safe(rel_path: str) -> Path | None:
    """
    Resolve rel_path relative to _ROOT, reject any path that escapes the root.
    Returns None if the path is unsafe or doesn't exist.
    """
    try:
        resolved = (_ROOT / rel_path).resolve()
        resolved.relative_to(_ROOT)   # raises ValueError if outside root
        return resolved
    except (ValueError, RuntimeError):
        return None


# ---------------------------------------------------------------------------
# Tools
# ---------------------------------------------------------------------------

@mcp.tool()
def search_files(
    query: str,
    path: str = ".",
    file_pattern: str = "*.py",
) -> str:
    """
    Search for a text pattern across source files in the project.

    Args:
        query:        Regular expression (or plain text) to search for.
        path:         Directory to search in, relative to project root. Defaults to ".".
        file_pattern: Glob pattern for file names to include. Default "*.py".

    Returns:
        Matching lines in "file:line: content" format, or a "no matches" message.
        Capped at 60 results to keep responses manageable.
    """
    search_root = _resolve_safe(path)
    if search_root is None or not search_root.exists():
        return f"Error: path '{path}' does not exist or is outside the project root."
    if not search_root.is_dir():
        return f"Error: '{path}' is not a directory."

    try:
        pattern = re.compile(query, re.IGNORECASE)
    except re.error as exc:
        return f"Error: invalid regex pattern '{query}': {exc}"

    matches: list[str] = []

    for file_path in sorted(search_root.rglob(file_pattern)):
        if _is_excluded(file_path.relative_to(_ROOT)):
            continue
        if not file_path.is_file():
            continue

        try:
            content = file_path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            continue

        rel = file_path.relative_to(_ROOT)
        for lineno, line in enumerate(content.splitlines(), 1):
            if pattern.search(line):
                matches.append(f"{rel}:{lineno}: {line.rstrip()}")
                if len(matches) >= _MAX_MATCHES:
                    matches.append(f"... (truncated — more than {_MAX_MATCHES} matches found)")
                    return "\n".join(matches)

    if not matches:
        return f"No matches found for '{query}' in '{path}' (pattern: {file_pattern})."
    return "\n".join(matches)


@mcp.tool()
def read_file(file_path: str) -> str:
    """
    Read the contents of a file in the project.

    Args:
        file_path: Path to the file, relative to the project root.
                   e.g. "backend/workers/search.py"

    Returns:
        File contents with line numbers, limited to 300 lines.
        Returns an error string if the file does not exist or is outside the project.
    """
    resolved = _resolve_safe(file_path)
    if resolved is None:
        return f"Error: '{file_path}' is outside the project root — access denied."
    if not resolved.exists():
        return f"Error: file '{file_path}' does not exist."
    if not resolved.is_file():
        return f"Error: '{file_path}' is a directory, not a file."

    try:
        lines = resolved.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError as exc:
        return f"Error reading '{file_path}': {exc}"

    truncated = len(lines) > _MAX_FILE_LINES
    displayed = lines[:_MAX_FILE_LINES]

    numbered = "\n".join(f"{i+1:4d}  {line}" for i, line in enumerate(displayed))
    if truncated:
        numbered += f"\n... (file truncated at {_MAX_FILE_LINES} lines; total {len(lines)} lines)"
    return numbered


@mcp.tool()
def list_directory(path: str = ".") -> str:
    """
    List files and subdirectories at the given path.

    Args:
        path: Directory path relative to project root. Defaults to project root.

    Returns:
        Formatted directory listing showing files and subdirectories.
        Hidden and cache directories are excluded.
    """
    resolved = _resolve_safe(path)
    if resolved is None or not resolved.exists():
        return f"Error: path '{path}' does not exist or is outside the project root."
    if not resolved.is_dir():
        return f"Error: '{path}' is not a directory."

    dirs: list[str] = []
    files: list[str] = []

    try:
        for entry in sorted(resolved.iterdir()):
            rel = entry.relative_to(_ROOT)
            if _is_excluded(rel):
                continue
            if entry.is_dir():
                dirs.append(f"  {entry.name}/")
            else:
                size_kb = entry.stat().st_size / 1024
                files.append(f"  {entry.name}  ({size_kb:.1f} KB)")
    except PermissionError as exc:
        return f"Error: permission denied reading '{path}': {exc}"

    lines = [f"Directory: {path or '.'}/"]
    if dirs:
        lines.append("Subdirectories:")
        lines.extend(dirs)
    if files:
        lines.append("Files:")
        lines.extend(files)
    if not dirs and not files:
        lines.append("  (empty)")
    return "\n".join(lines)


@mcp.tool()
def run_tests(test_path: str = "backend/tests/") -> str:
    """
    Run the pytest test suite and return the output.

    Args:
        test_path: Path to the test directory or file, relative to project root.
                   Defaults to "backend/tests/".

    Returns:
        pytest output including pass/fail counts, or an error message.
        Execution is capped at 120 seconds.
    """
    resolved = _resolve_safe(test_path)
    if resolved is None or not resolved.exists():
        return f"Error: test path '{test_path}' does not exist."

    cmd = [sys.executable, "-m", "pytest", str(resolved), "-v", "--tb=short", "--no-header"]
    logger.info("run_tests: executing %s", " ".join(cmd))

    try:
        result = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            cwd=str(_ROOT),
            timeout=120,
        )
        output = result.stdout + result.stderr
        if not output.strip():
            output = "(no output)"
        # Cap output at 4000 chars to stay within tool response limits
        if len(output) > 4000:
            output = output[:4000] + "\n... (output truncated)"
        return output
    except subprocess.TimeoutExpired:
        return "Error: test run timed out after 120 seconds."
    except Exception as exc:
        return f"Error running tests: {exc}"


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    mcp.run()
