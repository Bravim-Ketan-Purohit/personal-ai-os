import { useEffect, useState } from 'react';
import { MessageSquare, Calendar, Clock, Cpu, Settings } from 'lucide-react';
import ChatInterface from '@/components/ChatInterface';
import MorningBriefing from '@/components/MorningBriefing';
import ScheduleManager from '@/components/ScheduleManager';
import Config from '@/components/Config';
import { checkHealth } from '@/api';
import { cn } from '@/lib/utils';

const TABS = [
  { id: 'chat',      label: 'Chat',      icon: MessageSquare },
  { id: 'briefing',  label: 'Briefing',  icon: Calendar },
  { id: 'schedules', label: 'Schedules', icon: Clock },
  { id: 'config',    label: 'Config',    icon: Settings },
];

function BackendStatus() {
  const [status, setStatus] = useState('connecting'); // connecting | ok | error

  useEffect(() => {
    checkHealth()
      .then(() => setStatus('ok'))
      .catch(() => setStatus('error'));
  }, []);

  return (
    <div className="flex items-center gap-1.5 text-xs text-slate-400 select-none">
      <span
        className={cn(
          'inline-block w-1.5 h-1.5 rounded-full',
          status === 'connecting' && 'bg-slate-300 animate-pulse',
          status === 'ok'         && 'bg-emerald-400',
          status === 'error'      && 'bg-red-400'
        )}
      />
      {status === 'connecting' && 'Connecting…'}
      {status === 'ok'         && 'Connected'}
      {status === 'error'      && 'Backend offline'}
    </div>
  );
}

export default function App() {
  const [activeTab, setActiveTab] = useState('chat');

  return (
    <div className="h-screen flex flex-col overflow-hidden bg-white">
      {/* ── Header ── */}
      <header className="shrink-0 border-b border-slate-200 bg-white px-5 py-3 flex items-center justify-between">
        <div className="flex items-center gap-3">
          <div className="w-8 h-8 rounded-xl bg-blue-600 flex items-center justify-center shadow-sm">
            <Cpu className="h-4 w-4 text-white" />
          </div>
          <div>
            <h1 className="text-sm font-semibold text-slate-900 leading-none">AI Workspace OS</h1>
            <p className="text-[10px] text-slate-400 mt-0.5">Personal AI operating system</p>
          </div>
        </div>
        <BackendStatus />
      </header>

      {/* ── Tab nav ── */}
      <nav className="shrink-0 border-b border-slate-200 bg-white px-5 flex gap-0.5">
        {TABS.map(({ id, label, icon: Icon }) => (
          <button
            key={id}
            onClick={() => setActiveTab(id)}
            className={cn(
              'flex items-center gap-1.5 px-3 py-2.5 text-sm border-b-2 transition-colors',
              activeTab === id
                ? 'border-blue-600 text-blue-600 font-medium'
                : 'border-transparent text-slate-500 hover:text-slate-800 hover:border-slate-300'
            )}
          >
            <Icon className="h-3.5 w-3.5" />
            {label}
          </button>
        ))}
      </nav>

      {/* ── Content ── */}
      <main className="flex-1 min-h-0 overflow-hidden">
        <div className={cn('h-full', activeTab !== 'chat'      && 'hidden')}><ChatInterface /></div>
        <div className={cn('h-full', activeTab !== 'briefing'  && 'hidden')}><MorningBriefing /></div>
        <div className={cn('h-full', activeTab !== 'schedules' && 'hidden')}><ScheduleManager /></div>
        <div className={cn('h-full', activeTab !== 'config'    && 'hidden')}><Config /></div>
      </main>
    </div>
  );
}
