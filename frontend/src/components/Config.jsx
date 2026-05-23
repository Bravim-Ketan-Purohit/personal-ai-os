import { useCallback, useEffect, useRef, useState } from 'react';
import {
  Loader2, Plus, Trash2, RefreshCw, FolderOpen, CheckCircle2,
  Circle, Plug, Github, Mail, MessageSquare, Database,
  ExternalLink, LogOut, GitBranch, Calendar, Settings2,
  Search, ChevronDown, Lock, Star,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Separator } from '@/components/ui/separator';
import { Skeleton } from '@/components/ui/skeleton';
import {
  getWorkspaces, createWorkspace, activateWorkspace, deleteWorkspace,
  getGithubStatus, setGithubRepo, disconnectGithub, getGithubRepos,
  getNotionStatus, disconnectNotion,
  getGoogleStatus, disconnectGoogle,
  browseWorkspacePath,
} from '@/api';
import { cn } from '@/lib/utils';

const API_BASE = import.meta.env.VITE_API_URL || 'http://localhost:8000';

// ---------------------------------------------------------------------------
// Brand logos
// ---------------------------------------------------------------------------

function NotionLogo({ className }) {
  return (
    <svg viewBox="0 0 24 24" className={className} fill="currentColor">
      <path d="M4.459 4.208c.746.606 1.026.56 2.428.466l13.215-.793c.28 0 .047-.28-.046-.326L17.86 1.968c-.42-.326-.981-.7-2.055-.607L3.01 2.295c-.466.046-.56.28-.374.466zm.793 3.08v13.904c0 .747.373 1.027 1.214.98l14.523-.84c.841-.046.935-.56.935-1.167V6.354c0-.606-.233-.933-.748-.887l-15.177.887c-.56.047-.747.327-.747.933zm14.337.745c.093.42 0 .84-.42.888l-.7.14v10.264c-.608.327-1.168.514-1.635.514-.748 0-.935-.234-1.495-.933l-4.577-7.186v6.952L12.21 19s0 .84-1.168.84l-3.222.186c-.093-.186 0-.653.327-.746l.84-.233V9.854L7.822 9.76c-.094-.42.14-1.026.793-1.073l3.456-.233 4.764 7.279v-6.44l-1.215-.139c-.093-.514.28-.887.747-.933zM1.936 1.035l13.31-.98c1.634-.14 2.055-.047 3.082.7l4.249 2.986c.7.513.934.653.934 1.213v16.378c0 1.026-.373 1.634-1.68 1.726l-15.458.934c-.98.047-1.448-.093-1.962-.747l-3.129-4.06c-.56-.747-.793-1.306-.793-1.96V2.667c0-.839.374-1.54 1.447-1.632z" />
    </svg>
  );
}

function GoogleLogo({ className }) {
  return (
    <svg viewBox="0 0 24 24" className={className}>
      <path fill="#4285F4" d="M22.56 12.25c0-.78-.07-1.53-.2-2.25H12v4.26h5.92c-.26 1.37-1.04 2.53-2.21 3.31v2.77h3.57c2.08-1.92 3.28-4.74 3.28-8.09z" />
      <path fill="#34A853" d="M12 23c2.97 0 5.46-.98 7.28-2.66l-3.57-2.77c-.98.66-2.23 1.06-3.71 1.06-2.86 0-5.29-1.93-6.16-4.53H2.18v2.84C3.99 20.53 7.7 23 12 23z" />
      <path fill="#FBBC05" d="M5.84 14.09c-.22-.66-.35-1.36-.35-2.09s.13-1.43.35-2.09V7.07H2.18C1.43 8.55 1 10.22 1 12s.43 3.45 1.18 4.93l2.85-2.22.81-.62z" />
      <path fill="#EA4335" d="M12 5.38c1.62 0 3.06.56 4.21 1.64l3.15-3.15C17.45 2.09 14.97 1 12 1 7.7 1 3.99 3.47 2.18 7.07l3.66 2.84c.87-2.6 3.3-4.53 6.16-4.53z" />
    </svg>
  );
}

// ---------------------------------------------------------------------------
// Shared status chips
// ---------------------------------------------------------------------------

function ConnectedChip() {
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-medium text-emerald-700 bg-emerald-50 border border-emerald-100 px-2 py-0.5 rounded-full">
      <span className="w-1.5 h-1.5 rounded-full bg-emerald-500" />
      Connected
    </span>
  );
}

function EnvChip() {
  return (
    <span className="inline-flex items-center gap-1 text-[11px] font-medium text-slate-500 bg-slate-100 px-2 py-0.5 rounded-full">
      <Settings2 className="h-2.5 w-2.5" />
      Via .env
    </span>
  );
}

function NotConnectedChip() {
  return (
    <span className="inline-flex items-center gap-1 text-[11px] text-slate-400">
      <Circle className="h-3 w-3" />
      Not connected
    </span>
  );
}

function DisconnectBtn({ onClick, loading }) {
  return (
    <Button variant="ghost" size="sm" onClick={onClick} disabled={loading}
      className="h-7 text-xs text-slate-400 hover:text-red-600 hover:bg-red-50 gap-1 px-2">
      {loading ? <Loader2 className="h-3 w-3 animate-spin" /> : <LogOut className="h-3 w-3" />}
      Disconnect
    </Button>
  );
}

// ---------------------------------------------------------------------------
// Base row layout
// ---------------------------------------------------------------------------

function IntRow({ logo, name, sub, chips, actions, expanded, isLast }) {
  return (
    <div className={cn(!isLast && 'border-b border-slate-100')}>
      <div className="flex items-center gap-3 px-4 py-3.5">
        {/* 32px logo slot */}
        <div className="shrink-0">{logo}</div>

        {/* Name + subtitle */}
        <div className="flex-1 min-w-0">
          <p className="text-sm font-medium text-slate-800 leading-none">{name}</p>
          {sub && <p className="text-[11px] text-slate-400 mt-1 truncate">{sub}</p>}
        </div>

        {/* Chips + action buttons */}
        <div className="flex items-center gap-2 shrink-0">
          {chips}
          {actions}
        </div>
      </div>

      {/* Optional expanded sub-row (e.g. GitHub repo config) */}
      {expanded && (
        <div className="px-4 pb-3.5 pl-[52px]">{expanded}</div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// Notion row
// ---------------------------------------------------------------------------

function NotionRow({ isLast }) {
  const [status, setStatus] = useState(null);
  const [disconnecting, setDisconnecting] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try { setStatus(await getNotionStatus()); }
    catch { setStatus({ connected: false }); }
  }, []);

  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const v = p.get('notion');
    if (v === 'error') setError(`Notion: ${p.get('reason') || 'OAuth failed'}`);
    if (v) window.history.replaceState({}, '', window.location.pathname);
    load();
  }, [load]);

  const handleDisconnect = async () => {
    setDisconnecting(true);
    try { await disconnectNotion(); setStatus({ connected: false }); setError(''); }
    catch (e) { setError(e.message); }
    finally { setDisconnecting(false); }
  };

  const isIconUrl = status?.workspace_icon?.startsWith('http');

  const logo = (
    <div className="w-8 h-8 rounded-lg bg-white border border-slate-200 flex items-center justify-center shadow-sm overflow-hidden">
      {status?.connected && isIconUrl
        ? <img src={status.workspace_icon} className="w-full h-full object-cover" alt="" />
        : status?.connected && status?.workspace_icon
        ? <span className="text-base select-none">{status.workspace_icon}</span>
        : <NotionLogo className="h-[18px] w-[18px]" />}
    </div>
  );

  const sub = status?.connected
    ? [status.workspace_name, status.owner_name ? `by ${status.owner_name}` : null].filter(Boolean).join(' · ')
    : 'Search and read Notion pages';

  return (
    <>
      <IntRow
        logo={logo}
        name="Notion"
        sub={sub}
        isLast={isLast}
        chips={status === null
          ? <Skeleton className="h-5 w-16 rounded-full" />
          : status.connected
          ? <ConnectedChip />
          : <NotConnectedChip />}
        actions={status?.connected
          ? <DisconnectBtn onClick={handleDisconnect} loading={disconnecting} />
          : status !== null && (
            <Button size="sm" className="h-7 text-xs gap-1.5 px-3"
              onClick={() => window.location.href = `${API_BASE}/auth/notion`}>
              <NotionLogo className="h-3 w-3" />
              Connect
              <ExternalLink className="h-2.5 w-2.5 opacity-60" />
            </Button>
          )}
      />
      {error && (
        <p className="mx-4 -mt-2 mb-3 text-xs text-red-600 bg-red-50 border border-red-100 rounded px-3 py-1.5">{error}</p>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// RepoPicker — searchable dropdown for GitHub repositories
// ---------------------------------------------------------------------------

function RepoPicker({ currentRepo, onSelect, saving }) {
  const [open, setOpen] = useState(false);
  const [repos, setRepos] = useState([]);
  const [loadingRepos, setLoadingRepos] = useState(false);
  const [fetchError, setFetchError] = useState('');
  const [search, setSearch] = useState('');
  const containerRef = useRef(null);
  const searchRef = useRef(null);

  // Close when clicking outside
  useEffect(() => {
    const handler = (e) => {
      if (containerRef.current && !containerRef.current.contains(e.target)) {
        setOpen(false);
      }
    };
    document.addEventListener('mousedown', handler);
    return () => document.removeEventListener('mousedown', handler);
  }, []);

  // Focus search input when dropdown opens
  useEffect(() => {
    if (open && searchRef.current) searchRef.current.focus();
  }, [open]);

  const handleToggle = async () => {
    if (open) { setOpen(false); return; }
    setOpen(true);
    if (repos.length > 0) return;
    setLoadingRepos(true);
    setFetchError('');
    try {
      const data = await getGithubRepos();
      setRepos(data.repos || []);
    } catch (e) {
      setFetchError(e.message || 'Failed to load repositories');
    } finally {
      setLoadingRepos(false);
    }
  };

  const handleSelect = (repo) => {
    onSelect(repo.owner, repo.name);
    setOpen(false);
    setSearch('');
  };

  const filtered = repos.filter(r =>
    r.full_name.toLowerCase().includes(search.toLowerCase()) ||
    (r.description && r.description.toLowerCase().includes(search.toLowerCase()))
  );

  return (
    <div className="relative" ref={containerRef}>
      {/* Trigger */}
      <button
        type="button"
        onClick={handleToggle}
        disabled={saving}
        className={cn(
          'flex items-center gap-2 h-8 px-3 rounded-lg border text-xs transition-colors w-full max-w-[280px]',
          'bg-white hover:bg-slate-50 text-left',
          open
            ? 'border-blue-400 ring-1 ring-blue-200 text-slate-800'
            : 'border-slate-200 text-slate-600 hover:border-slate-300',
        )}
      >
        <GitBranch className="h-3.5 w-3.5 text-slate-400 shrink-0" />
        <span className={cn('flex-1 truncate font-mono', !currentRepo && 'text-slate-400 font-normal')}>
          {currentRepo || 'Choose a repository…'}
        </span>
        {saving
          ? <Loader2 className="h-3 w-3 animate-spin text-slate-400 shrink-0" />
          : <ChevronDown className={cn('h-3 w-3 text-slate-400 shrink-0 transition-transform', open && 'rotate-180')} />
        }
      </button>

      {/* Dropdown panel */}
      {open && (
        <div className="absolute top-full left-0 mt-1.5 w-80 bg-white border border-slate-200 rounded-xl shadow-xl z-50 overflow-hidden">
          {/* Search bar */}
          <div className="flex items-center gap-2 px-3 py-2.5 border-b border-slate-100">
            <Search className="h-3.5 w-3.5 text-slate-400 shrink-0" />
            <input
              ref={searchRef}
              value={search}
              onChange={e => setSearch(e.target.value)}
              placeholder="Search repositories…"
              className="flex-1 text-xs outline-none placeholder:text-slate-400 bg-transparent text-slate-800"
            />
            {search && (
              <button onClick={() => setSearch('')} className="text-slate-300 hover:text-slate-500 text-xs leading-none">✕</button>
            )}
          </div>

          {/* Body */}
          <div className="max-h-72 overflow-y-auto">
            {loadingRepos ? (
              <div className="flex flex-col items-center justify-center py-10 gap-2">
                <Loader2 className="h-5 w-5 animate-spin text-slate-300" />
                <span className="text-xs text-slate-400">Loading repositories…</span>
              </div>
            ) : fetchError ? (
              <p className="text-xs text-red-600 px-4 py-6 text-center">{fetchError}</p>
            ) : filtered.length === 0 ? (
              <p className="text-xs text-slate-400 px-4 py-6 text-center">
                {search ? `No repositories matching "${search}"` : 'No repositories found'}
              </p>
            ) : (
              filtered.map((repo, i) => {
                const isSelected = currentRepo === repo.full_name;
                return (
                  <button
                    key={repo.full_name}
                    type="button"
                    onClick={() => handleSelect(repo)}
                    className={cn(
                      'w-full flex items-start gap-3 px-4 py-2.5 text-left transition-colors',
                      i < filtered.length - 1 && 'border-b border-slate-50',
                      isSelected ? 'bg-blue-50' : 'hover:bg-slate-50',
                    )}
                  >
                    <div className="flex-1 min-w-0 pt-px">
                      <div className="flex items-center gap-1.5 flex-wrap">
                        <span className={cn('text-xs font-medium truncate', isSelected ? 'text-blue-700' : 'text-slate-800')}>
                          {repo.full_name}
                        </span>
                        {repo.private && (
                          <span className="inline-flex items-center gap-0.5 text-[10px] text-slate-400 bg-slate-100 px-1.5 py-px rounded-full shrink-0">
                            <Lock className="h-2.5 w-2.5" /> Private
                          </span>
                        )}
                      </div>
                      {repo.description && (
                        <p className="text-[11px] text-slate-400 truncate mt-0.5">{repo.description}</p>
                      )}
                      <div className="flex items-center gap-2.5 mt-1">
                        {repo.language && (
                          <span className="text-[10px] text-slate-400">{repo.language}</span>
                        )}
                        {repo.stars > 0 && (
                          <span className="inline-flex items-center gap-0.5 text-[10px] text-slate-400">
                            <Star className="h-2.5 w-2.5" />{repo.stars}
                          </span>
                        )}
                      </div>
                    </div>
                    {isSelected && <CheckCircle2 className="h-4 w-4 text-blue-500 shrink-0 mt-0.5" />}
                  </button>
                );
              })
            )}
          </div>

          {/* Footer count */}
          {!loadingRepos && !fetchError && repos.length > 0 && (
            <div className="px-4 py-2 border-t border-slate-100 bg-slate-50">
              <span className="text-[10px] text-slate-400">
                {search ? `${filtered.length} of ${repos.length}` : repos.length} repositor{repos.length !== 1 ? 'ies' : 'y'}
              </span>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

// ---------------------------------------------------------------------------
// GitHub row
// ---------------------------------------------------------------------------

function GithubRow({ isLast }) {
  const [status, setStatus] = useState(null);
  const [repoInput, setRepoInput] = useState('');
  const [repoLoading, setRepoLoading] = useState(false);
  const [disconnecting, setDisconnecting] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try {
      const d = await getGithubStatus();
      setStatus(d);
      if (d.connected) setRepoInput([d.repo_owner, d.repo_name].filter(Boolean).join('/'));
    } catch { setStatus({ connected: false }); }
  }, []);

  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const v = p.get('github');
    if (v === 'error') setError(`GitHub: ${p.get('reason') || 'OAuth failed'}`);
    if (v) window.history.replaceState({}, '', window.location.pathname);
    load();
  }, [load]);

  const handleDisconnect = async () => {
    setDisconnecting(true);
    try { await disconnectGithub(); setStatus({ connected: false }); setRepoInput(''); setError(''); }
    catch (e) { setError(e.message); }
    finally { setDisconnecting(false); }
  };

  const handlePickRepo = async (owner, repoName) => {
    setRepoLoading(true);
    setError('');
    try {
      const u = await setGithubRepo(owner, repoName);
      setStatus(u);
      setRepoInput(`${owner}/${repoName}`);
    } catch (e) { setError(e.message); }
    finally { setRepoLoading(false); }
  };

  const activeRepo = status?.repo_owner && status?.repo_name
    ? `${status.repo_owner}/${status.repo_name}` : null;

  const logo = (
    <div className="w-8 h-8 rounded-lg bg-slate-900 flex items-center justify-center shrink-0 overflow-hidden">
      {status?.connected && status.avatar_url
        ? <img src={status.avatar_url} className="w-full h-full object-cover" alt="" />
        : <Github className="h-4 w-4 text-white" />}
    </div>
  );

  const sub = status?.connected
    ? [status.login, activeRepo ? activeRepo : 'no repo set'].filter(Boolean).join(' · ')
    : 'Issues, pull requests, and project boards';

  const expanded = status?.connected && (
    <div className="space-y-1.5">
      <p className="text-[11px] text-slate-400 mb-2">
        Select the repository the agent will read issues, PRs, and project boards from.
      </p>
      <RepoPicker
        currentRepo={activeRepo}
        onSelect={handlePickRepo}
        saving={repoLoading}
      />
      {error && <p className="text-xs text-red-600 mt-1.5">{error}</p>}
    </div>
  );

  return (
    <>
      <IntRow
        logo={logo}
        name="GitHub"
        sub={sub}
        isLast={isLast}
        expanded={expanded}
        chips={status === null
          ? <Skeleton className="h-5 w-16 rounded-full" />
          : status.connected
          ? <ConnectedChip />
          : <NotConnectedChip />}
        actions={status?.connected
          ? <DisconnectBtn onClick={handleDisconnect} loading={disconnecting} />
          : status !== null && (
            <Button size="sm" className="h-7 text-xs gap-1.5 px-3"
              onClick={() => window.location.href = `${API_BASE}/auth/github`}>
              <Github className="h-3 w-3" />
              Connect
              <ExternalLink className="h-2.5 w-2.5 opacity-60" />
            </Button>
          )}
      />
      {error && !status?.connected && (
        <p className="mx-4 -mt-2 mb-3 text-xs text-red-600 bg-red-50 border border-red-100 rounded px-3 py-1.5">{error}</p>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Google row
// ---------------------------------------------------------------------------

function GoogleRow({ isLast }) {
  const [status, setStatus] = useState(null);
  const [disconnecting, setDisconnecting] = useState(false);
  const [error, setError] = useState('');

  const load = useCallback(async () => {
    try { setStatus(await getGoogleStatus()); }
    catch { setStatus({ connected: false }); }
  }, []);

  useEffect(() => {
    const p = new URLSearchParams(window.location.search);
    const v = p.get('google');
    if (v === 'error') setError(`Google: ${p.get('reason') || 'OAuth failed'}`);
    if (v) window.history.replaceState({}, '', window.location.pathname);
    load();
  }, [load]);

  const handleDisconnect = async () => {
    setDisconnecting(true);
    try { await disconnectGoogle(); setStatus({ connected: false }); setError(''); }
    catch (e) { setError(e.message); }
    finally { setDisconnecting(false); }
  };

  const logo = (
    <div className="w-8 h-8 rounded-lg bg-white border border-slate-200 flex items-center justify-center shrink-0 shadow-sm overflow-hidden">
      {status?.connected && status.user_picture
        ? <img src={status.user_picture} className="w-full h-full object-cover" alt="" />
        : <GoogleLogo className="h-4 w-4" />}
    </div>
  );

  const sub = status?.connected
    ? `${status.user_email || status.user_name || 'Connected'} · Gmail · Calendar`
    : 'Gmail inbox and Google Calendar';

  return (
    <>
      <IntRow
        logo={logo}
        name="Google"
        sub={sub}
        isLast={isLast}
        chips={status === null
          ? <Skeleton className="h-5 w-16 rounded-full" />
          : status.connected
          ? <ConnectedChip />
          : <NotConnectedChip />}
        actions={status?.connected
          ? <DisconnectBtn onClick={handleDisconnect} loading={disconnecting} />
          : status !== null && (
            <Button size="sm" className="h-7 text-xs gap-1.5 px-3"
              onClick={() => window.location.href = `${API_BASE}/auth/google`}>
              <GoogleLogo className="h-3.5 w-3.5" />
              Connect
              <ExternalLink className="h-2.5 w-2.5 opacity-60" />
            </Button>
          )}
      />
      {error && (
        <p className="mx-4 -mt-2 mb-3 text-xs text-red-600 bg-red-50 border border-red-100 rounded px-3 py-1.5">{error}</p>
      )}
    </>
  );
}

// ---------------------------------------------------------------------------
// Static env-backed rows (Confluence, Slack)
// ---------------------------------------------------------------------------

function EnvRow({ icon: Icon, iconBg, iconColor, name, sub, envKey, isLast }) {
  return (
    <IntRow
      isLast={isLast}
      logo={
        <div className={cn('w-8 h-8 rounded-lg flex items-center justify-center shrink-0', iconBg)}>
          <Icon className={cn('h-4 w-4', iconColor)} />
        </div>
      }
      name={name}
      sub={sub}
      chips={<EnvChip />}
      actions={
        <code className="text-[10px] text-slate-400 bg-slate-100 px-1.5 py-0.5 rounded font-mono">
          {envKey}
        </code>
      }
    />
  );
}

// ---------------------------------------------------------------------------
// WorkspaceRow
// ---------------------------------------------------------------------------

function WorkspaceRow({ workspace, onActivate, onDelete, activatingId, deletingId }) {
  const isActive = workspace.is_active;
  const isActivating = activatingId === workspace.id;
  const isDeleting = deletingId === workspace.id;

  return (
    <div className={cn(
      'flex items-center justify-between px-3 py-2.5 rounded-lg border transition-colors',
      isActive ? 'border-blue-200 bg-blue-50' : 'border-slate-100 bg-slate-50 hover:bg-slate-100',
    )}>
      <div className="flex items-center gap-3 min-w-0">
        <div className={cn('w-6 h-6 rounded-md flex items-center justify-center shrink-0',
          isActive ? 'bg-blue-600' : 'bg-slate-200')}>
          <FolderOpen className={cn('h-3 w-3', isActive ? 'text-white' : 'text-slate-500')} />
        </div>
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <span className="text-sm font-medium text-slate-800 truncate">{workspace.name}</span>
            {isActive && (
              <span className="shrink-0 inline-flex items-center gap-1 text-[10px] text-blue-700 font-semibold bg-blue-100 px-1.5 py-0.5 rounded-full">
                <CheckCircle2 className="h-2.5 w-2.5" />Active
              </span>
            )}
          </div>
          <code className="block text-[11px] text-slate-400 truncate">{workspace.path}</code>
          {workspace.description && (
            <p className="text-[11px] text-slate-400 truncate">{workspace.description}</p>
          )}
        </div>
      </div>

      <div className="flex items-center gap-1 shrink-0 ml-3">
        {!isActive && (
          <Button variant="outline" size="sm" onClick={() => onActivate(workspace.id)}
            disabled={isActivating || isDeleting} className="h-7 text-xs">
            {isActivating ? <Loader2 className="h-3 w-3 animate-spin" /> : 'Set active'}
          </Button>
        )}
        <Button variant="ghost" size="icon" onClick={() => onDelete(workspace.id)}
          disabled={isDeleting || isActivating}
          className="h-7 w-7 text-slate-400 hover:text-red-600 hover:bg-red-50">
          {isDeleting ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Trash2 className="h-3.5 w-3.5" />}
        </Button>
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Config — main page
// ---------------------------------------------------------------------------

export default function Config() {
  const [workspaces, setWorkspaces] = useState([]);
  const [loading, setLoading] = useState(false);
  const [addLoading, setAddLoading] = useState(false);
  const [browseLoading, setBrowseLoading] = useState(false);
  const [activatingId, setActivatingId] = useState(null);
  const [deletingId, setDeletingId] = useState(null);
  const [error, setError] = useState('');

  const [name, setName] = useState('');
  const [path, setPath] = useState('');
  const [description, setDescription] = useState('');

  const handleBrowse = async () => {
    setBrowseLoading(true);
    try {
      const data = await browseWorkspacePath();
      if (data.path) setPath(data.path);
    } catch { /* user cancelled */ }
    finally { setBrowseLoading(false); }
  };

  const loadWorkspaces = useCallback(async () => {
    setLoading(true);
    setError('');
    try { const d = await getWorkspaces(); setWorkspaces(d.workspaces || []); }
    catch (e) { setError(e.message); }
    finally { setLoading(false); }
  }, []);

  useEffect(() => { loadWorkspaces(); }, [loadWorkspaces]);

  const handleAdd = async (e) => {
    e.preventDefault();
    if (!name.trim() || !path.trim()) return;
    setAddLoading(true);
    setError('');
    try {
      await createWorkspace(name.trim(), path.trim(), description.trim() || null);
      setName(''); setPath(''); setDescription('');
      await loadWorkspaces();
    } catch (e) { setError(e.message); }
    finally { setAddLoading(false); }
  };

  const handleActivate = async (id) => {
    setActivatingId(id);
    try {
      await activateWorkspace(id);
      setWorkspaces(prev => prev.map(w => ({ ...w, is_active: w.id === id })));
    } catch (e) { setError(e.message); }
    finally { setActivatingId(null); }
  };

  const handleDelete = async (id) => {
    setDeletingId(id);
    try { await deleteWorkspace(id); setWorkspaces(prev => prev.filter(w => w.id !== id)); }
    catch (e) { setError(e.message); }
    finally { setDeletingId(null); }
  };

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-3xl mx-auto p-6 space-y-8">

        {/* ── Header ── */}
        <div className="flex items-center justify-between">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">Configuration</h2>
            <p className="text-xs text-slate-500 mt-0.5">Manage workspaces and connected integrations</p>
          </div>
          <Button variant="outline" size="sm" onClick={loadWorkspaces} disabled={loading}>
            {loading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <RefreshCw className="h-3.5 w-3.5" />}
            Refresh
          </Button>
        </div>

        {/* ── Coding Workspace ── */}
        <section>
          <div className="flex items-center gap-2 mb-4">
            <FolderOpen className="h-4 w-4 text-slate-500" />
            <h3 className="text-sm font-semibold text-slate-800">Coding Workspace</h3>
          </div>
          <p className="text-xs text-slate-500 mb-4 leading-relaxed">
            The active workspace tells the coding agent which codebase to search and modify.
            Only one workspace can be active at a time — nothing outside it is touched.
          </p>

          {/* Add form */}
          <Card className="mb-4">
            <CardHeader className="pb-3">
              <CardTitle className="text-sm">Add Workspace</CardTitle>
            </CardHeader>
            <CardContent>
              <form onSubmit={handleAdd} className="space-y-3">
                <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-1">Name</label>
                    <Input value={name} onChange={e => setName(e.target.value)}
                      placeholder="My Project" className="text-sm" />
                  </div>
                  <div>
                    <label className="block text-xs font-medium text-slate-600 mb-1">Path</label>
                    <div className="flex gap-2">
                      <Input value={path} onChange={e => setPath(e.target.value)}
                        placeholder="/Users/me/projects/my-app"
                        className="font-mono text-sm flex-1" />
                      <Button type="button" variant="outline" size="sm" onClick={handleBrowse}
                        disabled={browseLoading} className="shrink-0 gap-1.5 text-xs" title="Open folder picker">
                        {browseLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <FolderOpen className="h-3.5 w-3.5" />}
                        Browse
                      </Button>
                    </div>
                  </div>
                </div>
                <div>
                  <label className="block text-xs font-medium text-slate-600 mb-1">
                    Description <span className="text-slate-400 font-normal">(optional)</span>
                  </label>
                  <Input value={description} onChange={e => setDescription(e.target.value)}
                    placeholder="e.g. Main backend service, React frontend, …" className="text-sm" />
                </div>
                {error && (
                  <p className="text-xs text-red-600 rounded bg-red-50 border border-red-100 px-3 py-2">{error}</p>
                )}
                <div className="flex justify-end">
                  <Button type="submit" size="sm" disabled={addLoading || !name.trim() || !path.trim()}>
                    {addLoading ? <Loader2 className="h-3.5 w-3.5 animate-spin" /> : <Plus className="h-3.5 w-3.5" />}
                    Add Workspace
                  </Button>
                </div>
              </form>
            </CardContent>
          </Card>

          {/* Workspace list */}
          <Card>
            <CardHeader className="pb-3">
              <div className="flex items-center justify-between">
                <CardTitle className="text-sm">Workspaces</CardTitle>
                <span className="text-xs text-slate-400">
                  {workspaces.length} workspace{workspaces.length !== 1 ? 's' : ''}
                </span>
              </div>
            </CardHeader>
            <Separator />
            <CardContent className="pt-4">
              {loading ? (
                <div className="space-y-3">
                  {[1, 2].map(i => <Skeleton key={i} className="h-14 w-full rounded-lg" />)}
                </div>
              ) : workspaces.length === 0 ? (
                <div className="flex flex-col items-center py-10 text-center">
                  <FolderOpen className="h-8 w-8 text-slate-200 mb-2" />
                  <p className="text-sm text-slate-500">No workspaces configured</p>
                  <p className="text-xs text-slate-400 mt-0.5">Add one above to target a specific codebase</p>
                </div>
              ) : (
                <div className="space-y-2">
                  {workspaces.map(ws => (
                    <WorkspaceRow key={ws.id} workspace={ws}
                      onActivate={handleActivate} onDelete={handleDelete}
                      activatingId={activatingId} deletingId={deletingId} />
                  ))}
                </div>
              )}
            </CardContent>
          </Card>
        </section>

        {/* ── Integrations ── */}
        <section>
          <div className="flex items-center gap-2 mb-4">
            <Plug className="h-4 w-4 text-slate-500" />
            <h3 className="text-sm font-semibold text-slate-800">Integrations</h3>
          </div>
          <p className="text-xs text-slate-500 mb-4 leading-relaxed">
            Connect your tools so agents can search, read, and act across your workspace.
            OAuth connections use live credentials; env-backed tools read from your{' '}
            <code className="bg-slate-100 px-1 rounded">.env</code> file.
          </p>

          <Card className="divide-y divide-slate-100">
            {/* Table header */}
            <div className="flex items-center gap-3 px-4 py-2 bg-slate-50 rounded-t-xl">
              <div className="w-8 shrink-0" />
              <span className="flex-1 text-[10px] font-semibold uppercase tracking-wider text-slate-400">
                Service
              </span>
              <span className="text-[10px] font-semibold uppercase tracking-wider text-slate-400 pr-1">
                Status &amp; Action
              </span>
            </div>

            <NotionRow />
            <GithubRow />
            <GoogleRow />
            <EnvRow
              icon={Database} iconBg="bg-blue-50" iconColor="text-blue-600"
              name="Confluence" sub="Search and read Confluence spaces" envKey="CONFLUENCE_API_TOKEN"
            />
            <EnvRow
              icon={MessageSquare} iconBg="bg-purple-50" iconColor="text-purple-600"
              name="Slack" sub="Search channels and read message threads" envKey="SLACK_BOT_TOKEN"
              isLast
            />
          </Card>
        </section>

      </div>
    </div>
  );
}
