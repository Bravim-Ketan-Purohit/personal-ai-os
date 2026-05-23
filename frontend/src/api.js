const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// ---------------------------------------------------------------------------
// SSE streaming
// ---------------------------------------------------------------------------

/**
 * Async generator that streams SSE events from POST /chat.
 * Yields { type: string, data: object } for each event frame.
 */
export async function* streamChat(message) {
  let response;
  try {
    response = await fetch(`${API_BASE}/chat`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message }),
    });
  } catch (err) {
    yield { type: 'error', data: { message: `Network error: ${err.message}` } };
    return;
  }

  if (!response.ok) {
    yield { type: 'error', data: { message: `Server error: ${response.status} ${response.statusText}` } };
    return;
  }

  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';

  while (true) {
    let done, value;
    try {
      ({ done, value } = await reader.read());
    } catch {
      break;
    }
    if (done) break;

    buffer += decoder.decode(value, { stream: true });

    // SSE frames are separated by double newline
    const parts = buffer.split('\n\n');
    buffer = parts.pop() ?? '';

    for (const part of parts) {
      const trimmed = part.trim();
      if (!trimmed) continue;

      let eventType = 'message';
      let dataStr = '';

      for (const line of trimmed.split('\n')) {
        if (line.startsWith('event:')) eventType = line.slice(6).trim();
        else if (line.startsWith('data:')) dataStr = line.slice(5).trim();
      }

      if (!dataStr) continue;
      try {
        yield { type: eventType, data: JSON.parse(dataStr) };
      } catch {
        // skip malformed frames
      }
    }
  }
}

// ---------------------------------------------------------------------------
// REST endpoints
// ---------------------------------------------------------------------------

async function apiFetch(path, options = {}) {
  const res = await fetch(`${API_BASE}${path}`, {
    headers: { 'Content-Type': 'application/json' },
    ...options,
  });
  if (!res.ok) {
    const text = await res.text().catch(() => res.statusText);
    throw new Error(`${res.status}: ${text}`);
  }
  return res.json();
}

export const checkHealth = () => apiFetch('/health');

export const getLatestBriefing = () => apiFetch('/briefing/latest');

export const getSchedules = () => apiFetch('/schedule');

export const addSchedule = (cron_expr, worker_type, custom_goal = null) =>
  apiFetch('/schedule', {
    method: 'POST',
    body: JSON.stringify({ cron_expr, worker_type, custom_goal: custom_goal || null }),
  });

export const deleteSchedule = (job_id) =>
  apiFetch(`/schedule/${job_id}`, { method: 'DELETE' });

export const runScheduleNow = (job_id) =>
  apiFetch(`/schedule/${job_id}/run`, { method: 'POST' });

export const getTasks = () => apiFetch('/tasks');

export const evaluateTask = (task_goal, checklist) =>
  apiFetch('/evaluate', {
    method: 'POST',
    body: JSON.stringify({ task_goal, checklist }),
  });

// Notion OAuth
export const getNotionStatus = () => apiFetch('/auth/notion/status');

export const disconnectNotion = () =>
  apiFetch('/auth/notion', { method: 'DELETE' });

// GitHub OAuth
export const getGithubStatus = () => apiFetch('/auth/github/status');

export const setGithubRepo = (repo_owner, repo_name) =>
  apiFetch('/auth/github/repo', {
    method: 'POST',
    body: JSON.stringify({ repo_owner, repo_name }),
  });

export const disconnectGithub = () =>
  apiFetch('/auth/github', { method: 'DELETE' });

export const getGithubRepos = () => apiFetch('/auth/github/repos');

// Google OAuth (Gmail + Calendar)
export const getGoogleStatus = () => apiFetch('/auth/google/status');

export const disconnectGoogle = () =>
  apiFetch('/auth/google', { method: 'DELETE' });

// Workspace
export const getWorkspaces = () => apiFetch('/workspace');

export const browseWorkspacePath = () => apiFetch('/workspace/browse');

export const createWorkspace = (name, path, description = null) =>
  apiFetch('/workspace', {
    method: 'POST',
    body: JSON.stringify({ name, path, description }),
  });

export const activateWorkspace = (id) =>
  apiFetch(`/workspace/${id}/activate`, { method: 'POST' });

export const deleteWorkspace = (id) =>
  apiFetch(`/workspace/${id}`, { method: 'DELETE' });
