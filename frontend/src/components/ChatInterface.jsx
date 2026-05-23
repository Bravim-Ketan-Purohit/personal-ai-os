import { useCallback, useEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import {
  Send, Loader2, Search, Mail, FileText, Code2, Calendar,
  ChevronDown, Copy, Check, Bot, Cpu,
} from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Textarea } from '@/components/ui/textarea';
import { Card, CardContent, CardHeader } from '@/components/ui/card';
import { Separator } from '@/components/ui/separator';
import { Badge } from '@/components/ui/badge';
import TaskChecklist from '@/components/TaskChecklist';
import { streamChat } from '@/api';
import { cn } from '@/lib/utils';

// ---------------------------------------------------------------------------
// Intent config
// ---------------------------------------------------------------------------

const INTENT_CONFIG = {
  search:   { icon: Search,   className: 'bg-blue-100 text-blue-700',   label: 'Search' },
  comms:    { icon: Mail,     className: 'bg-purple-100 text-purple-700', label: 'Comms' },
  docs:     { icon: FileText, className: 'bg-green-100 text-green-700', label: 'Docs' },
  coding:   { icon: Code2,    className: 'bg-orange-100 text-orange-700', label: 'Coding' },
  briefing: { icon: Calendar, className: 'bg-amber-100 text-amber-700',  label: 'Briefing' },
};

// ---------------------------------------------------------------------------
// Sub-components
// ---------------------------------------------------------------------------

function IntentBadge({ intent }) {
  const cfg = INTENT_CONFIG[intent] ?? { icon: Cpu, className: 'bg-slate-100 text-slate-700', label: intent };
  const Icon = cfg.icon;
  return (
    <span className={cn('inline-flex items-center gap-1 rounded-full px-2 py-0.5 text-xs font-semibold', cfg.className)}>
      <Icon className="h-3 w-3" />
      {cfg.label}
    </span>
  );
}

function CopyButton({ text }) {
  const [copied, setCopied] = useState(false);
  const handle = useCallback(() => {
    navigator.clipboard.writeText(text).then(() => {
      setCopied(true);
      setTimeout(() => setCopied(false), 1500);
    });
  }, [text]);
  return (
    <button onClick={handle} className="text-xs text-slate-400 hover:text-slate-700 flex items-center gap-1">
      {copied ? <Check className="h-3 w-3 text-emerald-500" /> : <Copy className="h-3 w-3" />}
      {copied ? 'Copied' : 'Copy'}
    </button>
  );
}

function SourcesList({ sources }) {
  const [open, setOpen] = useState(false);
  if (!sources?.length) return null;
  const labels = [...new Set(sources.map(s => s.source))].join(', ');
  return (
    <div className="mt-3 pt-3 border-t border-slate-100">
      <button
        onClick={() => setOpen(v => !v)}
        className="flex items-center gap-1 text-xs text-slate-400 hover:text-slate-600 transition-colors"
      >
        <ChevronDown className={cn('h-3 w-3 transition-transform', open && 'rotate-180')} />
        {sources.length} source{sources.length !== 1 ? 's' : ''} · {labels}
      </button>
      {open && (
        <div className="mt-2 space-y-1">
          {sources.map((s, i) => (
            <div key={i} className="flex items-start gap-2 text-xs">
              <span className="shrink-0 font-mono bg-slate-100 text-slate-500 px-1 rounded">{s.source}</span>
              <span className="text-slate-600 truncate">{s.title}</span>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function DraftActionItem({ action }) {
  const [expanded, setExpanded] = useState(false);

  if (action.type === 'code_change') {
    return (
      <div className="rounded-lg border border-slate-200 overflow-hidden text-xs">
        <div className="flex items-center justify-between px-3 py-2 bg-slate-50 border-b border-slate-100">
          <div className="flex items-center gap-2 min-w-0">
            <Badge variant="outline" className="shrink-0 text-[10px]">{action.operation || 'edit'}</Badge>
            <code className="text-slate-700 truncate">{action.file_path}</code>
          </div>
          <button
            onClick={() => setExpanded(v => !v)}
            className="ml-2 shrink-0 text-slate-400 hover:text-slate-700"
          >
            {expanded ? 'Hide' : 'View'} code
          </button>
        </div>
        {action.description && (
          <div className="px-3 py-1.5 text-slate-600 bg-white">{action.description}</div>
        )}
        {expanded && (
          <pre className="p-3 bg-slate-900 text-slate-100 text-[11px] overflow-x-auto max-h-72 leading-relaxed">
            <code>{action.content}</code>
          </pre>
        )}
      </div>
    );
  }

  // Comms reply draft
  const platform = action.platform === 'gmail' ? '📧' : '💬';
  const recipient = action.to || action.channel || '';
  return (
    <div className="rounded-lg border border-slate-200 overflow-hidden text-xs">
      <div className="flex items-center justify-between px-3 py-2 bg-slate-50 border-b border-slate-100">
        <span className="text-slate-700 truncate">
          {platform} {recipient}{action.subject ? ` — ${action.subject}` : ''}
        </span>
        <CopyButton text={action.body || ''} />
      </div>
      <div className="px-3 py-2.5 text-slate-700 whitespace-pre-wrap max-h-40 overflow-y-auto bg-white leading-relaxed">
        {action.body}
      </div>
    </div>
  );
}

function DraftActions({ actions }) {
  if (!actions?.length) return null;
  const isCode = actions[0]?.type === 'code_change';
  return (
    <div className="mt-3 pt-3 border-t border-slate-100">
      <p className="text-xs font-semibold text-slate-600 mb-2">
        {isCode ? '📝 Proposed Changes' : '✉️ Draft Replies'} ({actions.length})
      </p>
      <div className="space-y-2">
        {actions.map((action, i) => <DraftActionItem key={i} action={action} />)}
      </div>
    </div>
  );
}

function MessageBubble({ message }) {
  const { userMessage, status, taskDef, checklist, text, sources, draftActions, error } = message;

  return (
    <div className="space-y-3 max-w-3xl mx-auto">
      {/* User bubble */}
      <div className="flex justify-end">
        <div className="bg-blue-600 text-white rounded-2xl rounded-tr-sm px-4 py-2.5 max-w-xl text-sm leading-relaxed shadow-sm">
          {userMessage}
        </div>
      </div>

      {/* Classifying indicator */}
      {status === 'classifying' && (
        <div className="flex items-center gap-2 text-xs text-slate-400 px-1">
          <Loader2 className="h-3.5 w-3.5 animate-spin text-blue-400" />
          Classifying your request…
        </div>
      )}

      {/* Response card */}
      {(taskDef || error) && (
        <Card className="shadow-sm">
          {/* Task definition header */}
          {taskDef && (
            <CardHeader className="pb-0">
              <div className="flex items-start gap-2 flex-wrap">
                <IntentBadge intent={taskDef.intent} />
                <span className="text-xs text-slate-600 flex-1 leading-relaxed min-w-0">
                  {taskDef.task_goal}
                </span>
              </div>
            </CardHeader>
          )}

          <CardContent className={cn('space-y-4', taskDef ? 'pt-4' : 'pt-5')}>
            {/* Checklist */}
            {checklist?.length > 0 && (
              <div>
                <TaskChecklist steps={checklist} />
                {(text || draftActions?.length > 0 || sources?.length > 0) && (
                  <Separator className="mt-4" />
                )}
              </div>
            )}

            {/* Streaming / response text */}
            {text && (
              <div className="prose prose-sm prose-slate max-w-none">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>{text}</ReactMarkdown>
              </div>
            )}

            {/* Error */}
            {error && (
              <div className="rounded-md bg-red-50 border border-red-200 px-3 py-2 text-xs text-red-700">
                ⚠️ {error}
              </div>
            )}

            {/* Draft actions */}
            <DraftActions actions={draftActions} />

            {/* Sources */}
            <SourcesList sources={sources} />
          </CardContent>
        </Card>
      )}
    </div>
  );
}

function EmptyState() {
  const suggestions = [
    'Search for documentation about our onboarding process',
    'Check my emails and draft replies to urgent messages',
    'Fetch the latest docs about our API architecture',
    'Add a caching layer to the search worker',
  ];
  return (
    <div className="flex flex-col items-center justify-center h-full py-16 text-center px-4">
      <div className="w-12 h-12 rounded-2xl bg-blue-50 border border-blue-100 flex items-center justify-center mb-4">
        <Bot className="h-6 w-6 text-blue-500" />
      </div>
      <h3 className="text-base font-semibold text-slate-800 mb-1">AI Workspace OS</h3>
      <p className="text-sm text-slate-500 mb-6 max-w-sm">
        Your personal AI operating system. Ask me to search docs, handle communications, or write code.
      </p>
      <div className="grid grid-cols-1 sm:grid-cols-2 gap-2 max-w-xl w-full">
        {suggestions.map((s, i) => (
          <button
            key={i}
            className="text-left px-3 py-2.5 rounded-lg border border-slate-200 bg-white hover:border-blue-300 hover:bg-blue-50 text-xs text-slate-600 hover:text-blue-700 transition-colors"
          >
            {s}
          </button>
        ))}
      </div>
    </div>
  );
}

// ---------------------------------------------------------------------------
// Main component
// ---------------------------------------------------------------------------

export default function ChatInterface({ onSuggestion }) {
  const [messages, setMessages] = useState([]);
  const [input, setInput] = useState('');
  const [isStreaming, setIsStreaming] = useState(false);
  const scrollRef = useRef(null);
  const textareaRef = useRef(null);

  // Auto-scroll to bottom when messages change
  useEffect(() => {
    scrollRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [messages]);

  const handleSend = useCallback(async (overrideText) => {
    const text = (overrideText ?? input).trim();
    if (!text || isStreaming) return;

    setInput('');
    setIsStreaming(true);
    textareaRef.current?.focus();

    const msgId = crypto.randomUUID();

    setMessages(prev => [...prev, {
      id: msgId,
      userMessage: text,
      status: 'classifying',
      taskDef: null,
      checklist: [],
      text: '',
      sources: [],
      draftActions: [],
      error: null,
      isComplete: false,
    }]);

    const update = (updater) =>
      setMessages(prev => prev.map(m => m.id === msgId ? updater(m) : m));

    try {
      for await (const { type, data } of streamChat(text)) {
        if (type === 'status') {
          update(m => ({ ...m, status: 'classifying' }));
        } else if (type === 'task_definition') {
          update(m => ({
            ...m,
            status: 'working',
            taskDef: data,
            checklist: data.checklist || [],
          }));
        } else if (type === 'checklist') {
          update(m => ({
            ...m,
            checklist: m.checklist.map(item =>
              item.id === data.id ? { ...item, status: data.status } : item
            ),
          }));
        } else if (type === 'text') {
          update(m => ({ ...m, text: m.text + (data.content || '') }));
        } else if (type === 'result') {
          update(m => ({
            ...m,
            sources: data.raw_sources || [],
            draftActions: data.draft_actions || [],
            checklist: data.checklist_progress?.length ? data.checklist_progress : m.checklist,
            error: data.error || null,
          }));
        } else if (type === 'error') {
          update(m => ({ ...m, error: data.message || 'An error occurred', status: 'error' }));
        } else if (type === 'done') {
          update(m => ({ ...m, isComplete: true, status: 'done' }));
        }
      }
    } catch (err) {
      update(m => ({ ...m, error: err.message, isComplete: true, status: 'error' }));
    } finally {
      setIsStreaming(false);
    }
  }, [input, isStreaming]);

  const handleKeyDown = (e) => {
    if ((e.metaKey || e.ctrlKey) && e.key === 'Enter') {
      e.preventDefault();
      handleSend();
    }
  };

  // Allow parent to inject a suggestion (e.g. clicking an empty-state card)
  useEffect(() => {
    if (onSuggestion) {
      const unsub = onSuggestion((s) => {
        setInput(s);
        textareaRef.current?.focus();
      });
      return unsub;
    }
  }, [onSuggestion]);

  return (
    <div className="flex flex-col h-full bg-slate-50">
      {/* Messages area */}
      <div className="flex-1 overflow-y-auto px-4 py-6">
        {messages.length === 0 ? (
          <EmptyState />
        ) : (
          <div className="space-y-6">
            {messages.map(msg => <MessageBubble key={msg.id} message={msg} />)}
          </div>
        )}
        <div ref={scrollRef} className="h-1" />
      </div>

      {/* Input bar */}
      <div className="border-t border-slate-200 bg-white px-4 py-3">
        <div className="max-w-3xl mx-auto flex gap-2 items-end">
          <Textarea
            ref={textareaRef}
            value={input}
            onChange={e => setInput(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="Ask anything… ⌘+Enter to send"
            rows={2}
            className="resize-none text-sm leading-relaxed"
            disabled={isStreaming}
          />
          <Button
            onClick={() => handleSend()}
            disabled={isStreaming || !input.trim()}
            size="icon"
            className="h-[62px] w-10 shrink-0"
          >
            {isStreaming
              ? <Loader2 className="h-4 w-4 animate-spin" />
              : <Send className="h-4 w-4" />}
          </Button>
        </div>
        <p className="text-center text-[10px] text-slate-300 mt-1.5">
          ⌘+Enter to send · Responses may be imperfect · All drafts require your review
        </p>
      </div>
    </div>
  );
}
