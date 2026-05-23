import { useCallback, useEffect, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import remarkGfm from 'remark-gfm';
import { Calendar, RefreshCw, Loader2 } from 'lucide-react';
import { Button } from '@/components/ui/button';
import { Card, CardContent, CardHeader, CardTitle } from '@/components/ui/card';
import { Skeleton } from '@/components/ui/skeleton';
import { getLatestBriefing } from '@/api';

export default function MorningBriefing() {
  const [briefing, setBriefing] = useState(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState(null);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const data = await getLatestBriefing();
      setBriefing(data);
    } catch (e) {
      setError(e.message);
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  return (
    <div className="h-full overflow-y-auto">
      <div className="max-w-3xl mx-auto p-6">
        {/* Header */}
        <div className="flex items-center justify-between mb-6">
          <div>
            <h2 className="text-lg font-semibold text-slate-900">Morning Briefing</h2>
            <p className="text-xs text-slate-500 mt-0.5">Generated daily at 07:00 UTC by the scheduler</p>
          </div>
          <Button variant="outline" size="sm" onClick={load} disabled={loading}>
            {loading
              ? <Loader2 className="h-3.5 w-3.5 animate-spin" />
              : <RefreshCw className="h-3.5 w-3.5" />}
            Refresh
          </Button>
        </div>

        {/* Loading skeleton */}
        {loading && (
          <Card>
            <CardContent className="pt-5 space-y-3">
              <Skeleton className="h-4 w-3/4" />
              <Skeleton className="h-4 w-full" />
              <Skeleton className="h-4 w-5/6" />
              <Skeleton className="h-4 w-2/3" />
            </CardContent>
          </Card>
        )}

        {/* Error state */}
        {!loading && error && (
          <div className="rounded-lg border border-red-200 bg-red-50 px-4 py-3 text-sm text-red-700">
            {error}
          </div>
        )}

        {/* Empty state */}
        {!loading && !error && !briefing?.summary && (
          <Card>
            <CardContent className="py-16 flex flex-col items-center text-center">
              <Calendar className="h-10 w-10 text-slate-200 mb-3" />
              <p className="text-sm font-medium text-slate-600">No briefing available yet</p>
              <p className="text-xs text-slate-400 mt-1">
                Briefings run automatically at 07:00 UTC.<br />
                You can also trigger one manually via the scheduler.
              </p>
            </CardContent>
          </Card>
        )}

        {/* Briefing content */}
        {!loading && briefing?.summary && (
          <Card>
            <CardHeader className="pb-3">
              <div className="flex items-center justify-between">
                <CardTitle className="text-sm font-semibold text-slate-900">Today's Summary</CardTitle>
                {briefing.created_at && (
                  <span className="text-xs text-slate-400">
                    {new Date(briefing.created_at).toLocaleString(undefined, {
                      dateStyle: 'medium', timeStyle: 'short',
                    })}
                  </span>
                )}
              </div>
            </CardHeader>
            <CardContent>
              <div className="prose prose-sm prose-slate max-w-none">
                <ReactMarkdown remarkPlugins={[remarkGfm]}>
                  {briefing.summary}
                </ReactMarkdown>
              </div>
            </CardContent>
          </Card>
        )}
      </div>
    </div>
  );
}
