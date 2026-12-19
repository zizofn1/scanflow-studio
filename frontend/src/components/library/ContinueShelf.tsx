import { useMemo, useState } from 'react';
import { Play, X } from 'lucide-react';
import type { CaptureSummary, StudioViewMode } from '../../types/scanflow';
import { formatChapterLabel } from '../../utils/grouping';
import { CoverImage } from '../CoverImage';

export interface ContinueShelfProps {
  captures: CaptureSummary[];
  onOpenChapter: (capture: CaptureSummary, autoRun?: boolean, openMode?: StudioViewMode) => void;
}

export function ContinueShelf({ captures, onOpenChapter }: ContinueShelfProps) {
  const [recentReadsTick, setRecentReadsTick] = useState(0);

  const removeFromRecentReads = (seriesKey: string) => {
    try {
      const recent = JSON.parse(localStorage.getItem('scanflow_recent_reads') || '[]') as Array<{
        folder: string;
        pct?: number;
        updatedAt?: number;
      }>;
      const byFolder = new Map(captures.map((c) => [c.folder, c]));
      const next = recent.filter((r) => {
        const cap = byFolder.get(r.folder);
        if (!cap) return false;
        return (cap.series || cap.title).toLowerCase() !== seriesKey;
      });
      localStorage.setItem('scanflow_recent_reads', JSON.stringify(next));
      setRecentReadsTick((t) => t + 1);
    } catch {
      // ignore
    }
  };

  const continueReadingItems = useMemo(() => {
    try {
      const recent = JSON.parse(localStorage.getItem('scanflow_recent_reads') || '[]') as Array<{
        folder: string;
        pct?: number;
        updatedAt?: number;
      }>;
      if (!Array.isArray(recent) || recent.length === 0) return [];
      const byFolder = new Map(captures.map((c) => [c.folder, c]));
      const seenSeries = new Set<string>();
      const out: Array<{ chapter: CaptureSummary; pct: number; seriesKey: string }> = [];
      for (const item of recent) {
        const cap = byFolder.get(item.folder);
        if (!cap) continue;
        const sKey = (cap.series || cap.title).toLowerCase();
        if (seenSeries.has(sKey)) continue;
        seenSeries.add(sKey);
        out.push({ chapter: cap, pct: Math.min(100, Math.max(0, Number(item.pct || 0))), seriesKey: sKey });
      }
      return out;
    } catch {
      return [];
    }
  }, [captures, recentReadsTick]);

  if (continueReadingItems.length === 0) return null;

  return (
    <section className="space-y-2.5">
      <div className="flex items-center justify-between">
        <h2 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-slate-400 flex items-center gap-1.5">
          <Play className="h-3.5 w-3.5 text-indigo-500 fill-current" />
          <span>Reprendre la lecture</span>
        </h2>
      </div>
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        {continueReadingItems.map(({ chapter, pct, seriesKey }) => (
          <div
            key={chapter.folder}
            className="group relative flex items-center gap-3 p-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] hover:border-indigo-500/60 transition-all"
          >
            <button
              type="button"
              onClick={() => onOpenChapter(chapter, false, 'lecture')}
              className="flex items-center gap-3 min-w-0 flex-1 text-left"
            >
              <div className="w-12 h-16 rounded-lg overflow-hidden bg-slate-900 shrink-0 border border-slate-200 dark:border-[#2a3146]">
                <CoverImage
                  src={chapter.cover_url}
                  alt={chapter.series || chapter.title}
                  fallbackTitle={chapter.series || chapter.title}
                  className="w-full h-full object-cover group-hover:scale-105 transition-transform"
                />
              </div>
              <div className="min-w-0 flex-1 space-y-1">
                <div className="text-xs font-bold text-slate-900 dark:text-white truncate pr-5">
                  {chapter.series || chapter.title}
                </div>
                <div className="flex items-center justify-between text-[11px] text-slate-500 dark:text-slate-400">
                  <span className="font-mono-tabular truncate">{formatChapterLabel(chapter)}</span>
                  <span className="font-mono-tabular text-indigo-500 font-semibold">{pct}%</span>
                </div>
                <div className="h-1.5 w-full rounded-full bg-slate-200 dark:bg-[#1e2436] overflow-hidden">
                  <div
                    className="h-full rounded-full bg-indigo-500"
                    style={{ width: `${Math.max(6, pct)}%` }}
                  />
                </div>
              </div>
            </button>
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                removeFromRecentReads(seriesKey);
              }}
              title="Retirer de Reprendre la lecture"
              aria-label={`Retirer ${chapter.series || chapter.title}`}
              className="absolute top-2 right-2 p-1 rounded-md text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 opacity-0 group-hover:opacity-100 focus:opacity-100 transition-opacity"
            >
              <X className="h-3.5 w-3.5" />
            </button>
          </div>
        ))}
      </div>
    </section>
  );
}
