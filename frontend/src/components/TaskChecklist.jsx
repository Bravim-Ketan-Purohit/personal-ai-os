import { CheckCircle2, Circle, Loader2, MinusCircle } from 'lucide-react';
import { cn } from '@/lib/utils';

const STATUS_CONFIG = {
  pending:     { icon: Circle,       color: 'text-slate-300',   label: 'text-slate-400' },
  in_progress: { icon: Loader2,      color: 'text-blue-500 animate-spin', label: 'text-slate-700 font-medium' },
  done:        { icon: CheckCircle2, color: 'text-emerald-500', label: 'text-slate-600' },
  skipped:     { icon: MinusCircle,  color: 'text-slate-300',   label: 'text-slate-400 line-through' },
};

export default function TaskChecklist({ steps = [] }) {
  if (!steps.length) return null;

  return (
    <ol className="space-y-1.5">
      {steps.map((step) => {
        const cfg = STATUS_CONFIG[step.status] ?? STATUS_CONFIG.pending;
        const Icon = cfg.icon;
        return (
          <li key={step.id} className="flex items-center gap-2.5">
            <Icon className={cn('h-3.5 w-3.5 shrink-0', cfg.color)} />
            <span className={cn('text-xs', cfg.label)}>{step.label}</span>
          </li>
        );
      })}
    </ol>
  );
}
