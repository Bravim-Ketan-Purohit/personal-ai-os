import { useCallback, useEffect, useRef, useState } from 'react';
import { Loader2, Plus, Trash2, RefreshCw, Clock, CheckCircle2, XCircle, ChevronDown, ChevronUp, Play } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { Separator } from '@/components/ui/separator';
import { addSchedule, deleteSchedule, getSchedules, runScheduleNow } from '@/api';
import { cn } from '@/lib/utils';

// Mirrors _DEFAULT_GOALS in scheduler.py — shown as placeholder when no custom goal is set
const DEFAULT_GOALS = {
  briefing: 'Run the morning briefing — scan comms, fetch docs, compile summary.',
  comms:    'Scan inbox and Slack for messages that need a reply.',
  docs:     'Fetch and summarise recent documentation updates.',
  search:   'Run a scheduled search sweep across all knowledge sources.',
  coding:   'Check for pending coding tasks and propose next steps.',
};

const WORKER_TYPES = [
  { value: 'briefing', label: 'Briefing',  description: 'Daily summary across all sources' },
  { value: 'comms',    label: 'Comms',     description: 'Email + Slack triage and draft replies' },
  { value: 'docs',     label: 'Docs',      description: 'Fetch docs from Notion, Confluence, Slack' },
  { value: 'search',   label: 'Search',    description: 'Search sweep across all knowledge sources' },
  { value: 'coding',   label: 'Coding',    description: 'Check pending coding tasks in your workspace' },
];

const INTENT_COLORS = {
  briefing: 'bg-amber-100 text-amber-700 border-amber-200',
  comms:    'bg-purple-100 text-purple-700 border-purple-200',
  docs:     'bg-green-100 text-green-700 border-green-200',
  search:   'bg-blue-100 text-blue-700 border-blue-200',
  coding:   'bg-orange-100 text-orange-700 border-orange-200',
};

function formatRelativeTime(isoString) {
  if (!isoString) return null;
  const diff = Date.now() - new Date(isoString).getTime();
  const mins  = Math.floor(diff / 60000);
  const hours = Math.floor(diff / 3600000);
  const days  = Math.floor(diff / 86400000);
  if (mins < 1)   return 'just now';
  if (mins < 60)  return `${mins}m ago`;
  if (hours < 24) return `${hours}h ago`;
  return `${days}d ago`;
}

function LastRunBadge({ status, runAt }) {
  if (!status) return <span className="text-xs text-slate-400">Never run</span>;
  const time = formatRelativeTime(runAt);
  return (
    <span className={cn(
      'inline-flex items-center gap-1 text-xs font-medium px-2 py-0.5 rounded-full border',
      status === 'success'
        ? 'bg-emerald-50 text-emerald-700 border-emerald-100'
        : 'bg-red-50 text-red-700 border-red-100',
    )}>
      {status === 'success'
        ? <CheckCircle2 className="h-3 w-3" />
        : <XCircle className="h-3 w-3" />}
      {status === 'success' ? 'Success' : 'Error'}{time ? ` · ${time}` : ''}
    </span>
  );
}

// How long to poll after triggering a manual run before giving up (ms)
const POLL_TIMEOUT_MS = 5 * 60 * 1000;
const POLL_INTERVAL_MS = 4000;

function JobRow({ job, onDelete, deleting, onRefresh }) {
  const [expanded, setExpanded]   = useState(false);
  const [running, setRunning]     = useState(false);
  const [runError, setRunError]   = useState('');
  const pollRef                   = useRef(null);
  const hasLastRun                = !!job.last_run_at;
  const effectiveGoal             = job.custom_goal || DEFAULT_GOALS[job.worker_type];

  // Clear polling on unmount
  useEffect(() => () => clearInterval(pollRef.current), []);

  const handleRunNow = async () => {
    setRunning(true);
    setRunError('');
    setExpanded(false);
    try {
      await runScheduleNow(job.job_id);
    } catch (e) {
      setRunError(e.message);
      setRunning(false);
      return;
    }

    // Poll until last_run_at changes (job finished) or timeout
    const startedAt = Date.now();
    const prevRunAt = job.last_run_at;

    pollRef.current = setInterval(async () => {
      if (Date.now() - startedAt > POLL_TIMEOUT_MS) {
        clearInterval(pollRef.current);
        setRunning(false);
        return;
      }
      try {
        const data = await onRefresh();           // refreshes the full list, returns updated job
        const updated = data?.find(j => j.job_id === job.job_id);
        if (updated && updated.last_run_at !== prevRunAt) {
          clearInterval(pollRef.current);
          setRunning(false);
          setExpanded(true);                       // auto-expand to show result
        }
      } catch {
        // keep polling
      }
    }, POLL_INTERVAL_MS);
  };

  return (
    <div className="rounded-lg border border-slate-100 bg-slate-50 overflow-hidden">
      {/* Main row */}
      <div className="flex items-center justify-between px-3 py-2.5 gap-3">
        <div className="flex items-center gap-3 min-w-0 flex-1">
          <code className="shrink-0 text-xs bg-white border border-slate-200 px-2 py-1 rounded font-mono text-slate-700">
            {job.cron_expr}
          </code>
          <span className={cn(
            'inline-flex items-center rounded-full px-2 py-0.5 text-xs font-medium shrink-0 border',
            INTENT_COLORS[job.worker_type] || 'bg-slate-100 text-slate-700 border-slate-200',
          )}>
            {job.worker_type}
          </span>
          {running
            ? (
              <span className="inline-flex items-center gap-1 text-xs text-blue-600 font-medium">
                <Loader2 className="h-3 w-3 animate-spin" /> Running…
              </span>
            )
            : <LastRunBadge status={job.last_run_status} runAt={job.last_run_at} />
          }
        </div>

        <div className="flex items-center gap-1 shrink-0">
          {/* Run now */}
          <Button
            variant="ghost"
            size="icon"
            onClick={handleRunNow}
            disabled={running || deleting}
            className="h-7 w-7 text-slate-400 hover:text-blue-600 hover:bg-blue-50"
            title="Run now (cron schedule unchanged)"
          >
            {running
              ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
              : <Play className="h-3.5 w-3.5" />}
          </Button>

          {/* Expand last run */}
          {hasLastRun && (
            <Button
              variant="ghost"
              size="icon"
              onClick={() => setExpanded(v => !v)}
              className="h-7 w-7 text-slate-400 hover:text-slate-700"
              title="Show last run details"
            >
              {expanded
                ? <ChevronUp className="h-3.5 w-3.5" />
                : <ChevronDown className="h-3.5 w-3.5" />}
            </Button>
          )}

          {/* Delete */}
          <Button
            variant="ghost"
            size="icon"
            onClick={() => onDelete(job.job_id)}
            disabled={deleting || running}
            className="h-7 w-7 text-slate-400 hover:text-red-600 hover:bg-red-50"
            title="Delete schedule"
          >
            {deleting
              ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
              : <Trash2 className="h-3.5 w-3.5" />}
          </Button>
        </div>
      </div>

      {/* Prompt preview */}
      <div className="px-3 pb-2.5 -mt-0.5">
        <p className="text-[11px] text-slate-400 leading-relaxed line-clamp-2">
          <span className="font-medium text-slate-500">Prompt: </span>
          {effectiveGoal}
        </p>
      </div>

      {/* Run error */}
      {runError && (
        <div className="mx-3 mb-2.5 px-2.5 py-1.5 bg-red-50 border border-red-100 rounded text-[11px] text-red-600">
          {runError}
        </div>
      )}

      {/* Last run expandable */}
      {expanded && hasLastRun && (
        <div className="border-t border-slate-200 px-3 py-2.5 bg-white">
          <div className="flex items-center gap-2 mb-1.5">
            <p className="text-[11px] font-medium text-slate-500">
              Last run · {new Date(job.last_run_at).toLocaleString(undefined, { dateStyle: 'medium', timeStyle: 'short' })}
            </p>
            {job.last_run_status === 'success'
              ? <CheckCircle2 className="h-3 w-3 text-emerald-500" />
              : <XCircle className="h-3 w-3 text-red-500" />}
          </div>
          {job.last_run_summary ? (
            <p className="text-[11px] text-slate-600 leading-relaxed whitespace-pre-wrap">
              {job.last_run_summary}
            </p>
          ) : (
            <p className="text-[11px] text-slate-400 italic">No summary available.</p>
          )}
        </div>
      )}
    </div>
  );
}

export default function ScheduleManager() {
  const [jobs, setJobs]               = useState([]);
  const [cronExpr, setCronExpr]       = useState('0 7 * * *');
  const [workerType, setWorkerType]   = useState('briefing');
  const [customGoal, setCustomGoal]   = useState('');
  const [loading, setLoading]         = useState(false);
  const [addLoading, setAddLoading]   = useState(false);
  const [deletingId, setDeletingId]   = useState(null);
  const [error, setError]             = useState('');

  const loadJobs = useCallback(async (silent = false) => {
    if (!silent) setLoading(true);
    setError('');
    try {
      const data = await getSchedules();
      const list = data.jobs || [];
      setJobs(list);
      return list;           // returned so JobRow polling can check for changes
    } catch (e) {
      setError(e.message);
      return [];
    } finally {
      if (!silent) setLoading(false);
    }
  }, []);

  useEffect(() => { loadJobs(); }, [loadJobs]);

  // Reset custom goal when worker type changes
  const handleWorkerTypeChange = (e) => {
    setWorkerType(e.target.value);
    setCustomGoal('');
  };

  const handleAdd = async (e) => {
    e.preventDefault();
    if (!cronExpr.trim()) return;
    setAddLoading(true);
    setError('');
    try {
      await addSchedule(cronExpr.trim(), workerType, customGoal.trim() || null);
      await loadJobs();
      setCronExpr('0 7 * * *');
      setWorkerType('briefing');
      setCustomGoal('');
    } catch (e) {
      setError(e.message);
    } finally {
      setAddLoading(false);
    }
  };

  const handleDelete = async (jobId) => {
    setDeletingId(jobId);
    try {
      await deleteSchedule(jobId);
      setJobs(prev => prev.filter(j => j.job_id !== jobId));
    } catch (e) {
      setError(e.message);
    } finally {
      setDeletingId(null);
    }
  };

  const effectivePlaceholder = DEFAULT_GOALS[workerType] || '';

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-3xl mx-auto p-6">

        {/* Header */}
        <div className="flex items-center justify-between mb-6">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">Schedule Manager</h2>
            <p className="text-xs text-slate-500 mt-0.5">Configure recurring automated tasks</p>
          </div>
          <Button variant="outline" size="sm" onClick={() => loadJobs()} disabled={loading}>
            {loading
              ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
              : <RefreshCw className="h-3.5 w-3.5" />}
            Refresh
          </Button>
        </div>

        {/* Add schedule form */}
        <Card className="mb-6">
          <CardHeader className="pb-3">
            <CardTitle className="text-sm">Add New Schedule</CardTitle>
          </CardHeader>
          <CardContent>
            <form onSubmit={handleAdd} className="space-y-4">

              <div className="flex gap-3 flex-wrap sm:flex-nowrap">
                {/* Cron expression */}
                <div className="flex-1 min-w-0">
                  <label className="block text-xs font-medium text-slate-600 mb-1">
                    Cron Expression
                  </label>
                  <Input
                    value={cronExpr}
                    onChange={e => setCronExpr(e.target.value)}
                    placeholder="0 7 * * *"
                    className="font-mono text-sm"
                  />
                  <p className="text-xs text-slate-400 mt-1.5 leading-relaxed">
                    <span className="font-medium">Examples:</span>{' '}
                    <code className="bg-slate-100 px-1 rounded">0 7 * * *</code> daily 7am ·{' '}
                    <code className="bg-slate-100 px-1 rounded">0 9 * * 1</code> Mon 9am ·{' '}
                    <code className="bg-slate-100 px-1 rounded">0 */6 * * *</code> every 6h
                  </p>
                </div>

                {/* Worker type */}
                <div className="w-40 shrink-0">
                  <label className="block text-xs font-medium text-slate-600 mb-1">
                    Worker Type
                  </label>
                  <select
                    value={workerType}
                    onChange={handleWorkerTypeChange}
                    className="flex h-9 w-full rounded-md border border-input bg-background px-3 py-1 text-sm shadow-sm focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
                  >
                    {WORKER_TYPES.map(wt => (
                      <option key={wt.value} value={wt.value}>{wt.label}</option>
                    ))}
                  </select>
                  <p className="text-[11px] text-slate-400 mt-1.5 leading-tight">
                    {WORKER_TYPES.find(w => w.value === workerType)?.description}
                  </p>
                </div>
              </div>

              {/* Custom goal / prompt */}
              <div>
                <label className="block text-xs font-medium text-slate-600 mb-1">
                  Prompt <span className="font-normal text-slate-400">(optional — leave blank to use default)</span>
                </label>
                <Textarea
                  value={customGoal}
                  onChange={e => setCustomGoal(e.target.value)}
                  placeholder={effectivePlaceholder}
                  className="text-sm resize-none"
                  rows={2}
                />
                {!customGoal && (
                  <p className="text-[11px] text-slate-400 mt-1.5">
                    Default: <span className="italic">{effectivePlaceholder}</span>
                  </p>
                )}
              </div>

              {error && (
                <p className="text-xs text-red-600 rounded bg-red-50 border border-red-100 px-3 py-2">
                  {error}
                </p>
              )}

              <div className="flex justify-end">
                <Button type="submit" size="sm" disabled={addLoading || !cronExpr.trim()}>
                  {addLoading
                    ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
                    : <Plus className="h-3.5 w-3.5" />}
                  Add Schedule
                </Button>
              </div>
            </form>
          </CardContent>
        </Card>

        {/* Active schedules */}
        <Card>
          <CardHeader className="pb-3">
            <div className="flex items-center justify-between">
              <CardTitle className="text-sm">Active Schedules</CardTitle>
              <span className="text-xs text-slate-400">{jobs.length} job{jobs.length !== 1 ? 's' : ''}</span>
            </div>
          </CardHeader>
          <Separator />
          <CardContent className="pt-4">
            {loading ? (
              <div className="space-y-3">
                {[1, 2].map(i => <Skeleton key={i} className="h-16 w-full rounded-lg" />)}
              </div>
            ) : jobs.length === 0 ? (
              <div className="flex flex-col items-center py-10 text-center">
                <Clock className="h-8 w-8 text-slate-200 mb-2" />
                <p className="text-sm text-slate-500">No scheduled jobs</p>
                <p className="text-xs text-slate-400 mt-0.5">Add one using the form above</p>
              </div>
            ) : (
              <div className="space-y-2">
                {jobs.map(job => (
                  <JobRow
                    key={job.job_id}
                    job={job}
                    onDelete={handleDelete}
                    deleting={deletingId === job.job_id}
                    onRefresh={() => loadJobs(true)}
                  />
                ))}
              </div>
            )}
          </CardContent>
        </Card>

      </div>
    </div>
  );
}
