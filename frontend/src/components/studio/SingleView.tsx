import { useCallback, useEffect, useRef, useState } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Columns2,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import type { CaptureDetail, CaptureSummary } from '../../types/scanflow';
import { extractSeriesName } from '../../utils/grouping';
import { formatShortChapterBadge } from '../../utils/chapterHelpers';
import { SplitCurtainViewer } from '../SplitCurtainViewer';

export interface SingleViewProps {
  chapter: CaptureSummary;
  detail: CaptureDetail;
  activePageIdx: number;
  onChangePageIdx: (updater: number | ((prev: number) => number)) => void;
  effectiveArabic: boolean;
  prevChapter?: CaptureSummary | null;
  nextChapter?: CaptureSummary | null;
  onSelectChapter?: (chapter: CaptureSummary) => void;
  onBackToSeries?: (seriesName: string) => void;
  onSaveReadingProgress?: (
    folder: string,
    payload: { pct: number; series?: string; title?: string; updated_at?: string }
  ) => void | Promise<void>;
  onMarkChapterRead?: () => void;
}

const PROGRESS_DEBOUNCE_MS = 1500;

export function SingleView({
  chapter,
  detail,
  activePageIdx,
  onChangePageIdx,
  effectiveArabic,
  prevChapter = null,
  nextChapter = null,
  onSelectChapter,
  onBackToSeries,
  onSaveReadingProgress,
  onMarkChapterRead,
}: SingleViewProps) {
  const [singleZoom, setSingleZoom] = useState(100);
  const [singleFit, setSingleFit] = useState<'width' | 'height'>('width');
  const [singleCurtain, setSingleCurtain] = useState(false);

  const confirmedRef = useRef<string | null>(chapter.read_confirmed_at ? chapter.folder : null);
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const pendingSaveRef = useRef<{
    folder: string;
    pct: number;
    series: string;
    title: string;
    updated_at: string;
  } | null>(null);
  const onSaveRef = useRef(onSaveReadingProgress);

  useEffect(() => {
    onSaveRef.current = onSaveReadingProgress;
  }, [onSaveReadingProgress]);

  useEffect(() => {
    confirmedRef.current = chapter.read_confirmed_at ? chapter.folder : null;
  }, [chapter.folder, chapter.read_confirmed_at]);

  const flushPendingSave = useCallback(() => {
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
      saveTimerRef.current = null;
    }
    const pending = pendingSaveRef.current;
    if (!pending) return;
    pendingSaveRef.current = null;
    void onSaveRef.current?.(pending.folder, {
      pct: pending.pct,
      series: pending.series,
      title: pending.title,
      updated_at: pending.updated_at,
    });
  }, []);

  useEffect(() => {
    const onVisibilityChange = () => {
      if (document.visibilityState === 'hidden') {
        flushPendingSave();
      }
    };
    const onBeforeUnload = () => {
      flushPendingSave();
    };
    document.addEventListener('visibilitychange', onVisibilityChange);
    window.addEventListener('beforeunload', onBeforeUnload);
    return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('beforeunload', onBeforeUnload);
      flushPendingSave();
    };
  }, [chapter.folder, flushPendingSave]);

  useEffect(() => {
    if (!chapter.folder || detail.images.length === 0) return;
    const pct = Math.min(100, Math.round(((activePageIdx + 1) / detail.images.length) * 100));
    const isLastPage = activePageIdx >= detail.images.length - 1;
    if (isLastPage) {
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      pendingSaveRef.current = null;
      void onSaveRef.current?.(chapter.folder, {
        pct: 100,
        series: chapter.series || '',
        title: chapter.title || chapter.folder,
        updated_at: new Date().toISOString(),
      });
      if (confirmedRef.current !== chapter.folder) {
        confirmedRef.current = chapter.folder;
        onMarkChapterRead?.();
      }
      return;
    }
    pendingSaveRef.current = {
      folder: chapter.folder,
      pct,
      series: chapter.series || '',
      title: chapter.title || chapter.folder,
      updated_at: new Date().toISOString(),
    };
    if (saveTimerRef.current) {
      clearTimeout(saveTimerRef.current);
    }
    saveTimerRef.current = setTimeout(() => {
      saveTimerRef.current = null;
      flushPendingSave();
    }, PROGRESS_DEBOUNCE_MS);
  }, [activePageIdx, chapter.folder, chapter.series, chapter.title, detail.images.length, flushPendingSave, onMarkChapterRead]);

  const saveNow = useCallback(
    (pct: number) => {
      if (!chapter.folder) return;
      if (saveTimerRef.current) {
        clearTimeout(saveTimerRef.current);
        saveTimerRef.current = null;
      }
      pendingSaveRef.current = null;
      void onSaveRef.current?.(chapter.folder, {
        pct,
        series: chapter.series || '',
        title: chapter.title || chapter.folder,
        updated_at: new Date().toISOString(),
      });
    },
    [chapter.folder, chapter.series, chapter.title]
  );

  const handleConfirmAndNavigate = (target: CaptureSummary | null) => {
    saveNow(100);
    if (confirmedRef.current !== chapter.folder) {
      confirmedRef.current = chapter.folder;
      onMarkChapterRead?.();
    }
    if (target) {
      onSelectChapter?.(target);
    } else {
      onBackToSeries?.(extractSeriesName(chapter));
    }
  };

  return (
    /* Mode 4: Single-Page Reader */
    <div className="space-y-4">
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
        <div className="flex items-center gap-2">
          <button
            type="button"
            disabled={activePageIdx <= 0}
            onClick={() => onChangePageIdx((p) => Math.max(0, p - 1))}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Prev</span>
          </button>
          <span className="font-mono-tabular font-semibold px-2 text-slate-900 dark:text-white">
            {activePageIdx + 1} / {detail.images.length}
          </span>
          <button
            type="button"
            disabled={activePageIdx >= detail.images.length - 1}
            onClick={() => onChangePageIdx((p) => Math.min(detail.images.length - 1, p + 1))}
            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
          >
            <span>Next</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={() => setSingleZoom((z) => Math.max(50, z - 15))}
            aria-label="Zoom out"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
          >
            <ZoomOut className="h-3.5 w-3.5" />
          </button>
          <span className="font-mono-tabular w-10 text-center">{singleZoom}%</span>
          <button
            type="button"
            onClick={() => setSingleZoom((z) => Math.min(180, z + 15))}
            aria-label="Zoom in"
            className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
          >
            <ZoomIn className="h-3.5 w-3.5" />
          </button>

          <button
            type="button"
            onClick={() => setSingleFit((f) => (f === 'width' ? 'height' : 'width'))}
            className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] font-medium hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
          >
            Fit: {singleFit === 'width' ? 'Width' : 'Height'}
          </button>

          {detail.images[activePageIdx]?.translated_url && (
            <button
              type="button"
              onClick={() => setSingleCurtain((c) => !c)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border font-semibold whitespace-nowrap ${
                singleCurtain
                  ? 'border-indigo-500 bg-indigo-500/15 text-indigo-600 dark:text-indigo-300'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-200'
              }`}
            >
              <Columns2 className="h-3.5 w-3.5" />
              <span>Split Curtain</span>
            </button>
          )}
        </div>
      </div>

      <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-950/5 dark:bg-[#07090e] p-6 flex justify-center overflow-auto max-h-[calc(100vh-260px)]">
        {detail.images[activePageIdx] && (
          <div
            style={{
              width: singleFit === 'width' ? `${Math.round(singleZoom * 0.72)}%` : 'auto',
            }}
          >
            {singleCurtain && detail.images[activePageIdx].translated_url ? (
              <SplitCurtainViewer
                originalUrl={detail.images[activePageIdx].url}
                translatedUrl={detail.images[activePageIdx].translated_url!}
                alt={`Page ${activePageIdx + 1}`}
                className="rounded-lg shadow-2xl"
              />
            ) : (
              <img
                src={
                  effectiveArabic && detail.images[activePageIdx].translated_url
                    ? detail.images[activePageIdx].translated_url
                    : detail.images[activePageIdx].url
                }
                alt={`Page ${activePageIdx + 1}`}
                referrerPolicy="no-referrer"
                style={singleFit === 'height' ? { maxHeight: `${Math.round(singleZoom * 0.72)}vh` } : undefined}
                className="w-full h-auto block rounded-lg shadow-2xl"
              />
            )}
          </div>
        )}
      </div>

      {/* Bottom Prev / Next or Retour au manhwa Bar */}
      <div className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] px-4 py-2.5">
        <button
          type="button"
          disabled={!prevChapter}
          onClick={() => {
            flushPendingSave();
            if (prevChapter) onSelectChapter?.(prevChapter);
          }}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40 whitespace-nowrap"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>{prevChapter ? `Prev (${formatShortChapterBadge(prevChapter)})` : 'No Previous Chapter'}</span>
        </button>

        <span className="text-xs font-mono-tabular text-slate-500 dark:text-slate-400">
          {detail.images.length} pages · {effectiveArabic ? 'Arabic Typeset' : 'Original Source'}
        </span>

        {nextChapter ? (
          <button
            type="button"
            onClick={() => handleConfirmAndNavigate(nextChapter)}
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold whitespace-nowrap"
          >
            <span>Next ({formatShortChapterBadge(nextChapter)})</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        ) : (
          <button
            type="button"
            onClick={() => handleConfirmAndNavigate(null)}
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold whitespace-nowrap"
          >
            <span>Retour au manhwa</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        )}
      </div>
    </div>
  );
}
