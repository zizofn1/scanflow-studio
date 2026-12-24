import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import {
  ArrowLeft,
  ArrowRight,
  Columns2,
  Pause,
  Play,
  ScanText,
  SlidersHorizontal,
} from 'lucide-react';
import type { CaptureDetail, CaptureSummary } from '../../types/scanflow';
import { extractSeriesName } from '../../utils/grouping';
import { formatShortChapterBadge } from '../../utils/chapterHelpers';
import { SplitCurtainViewer } from '../SplitCurtainViewer';

export interface WebtoonViewProps {
  chapter: CaptureSummary;
  detail: CaptureDetail;
  scrollContainerRef: RefObject<HTMLDivElement | null>;
  readingWidthPct: number;
  onChangeReadingWidthPct: (val: number) => void;
  gapless: boolean;
  onToggleGapless: () => void;
  autoScroll: boolean;
  onToggleAutoScroll: () => void;
  autoScrollSpeed: number;
  onChangeAutoScrollSpeed: (val: number) => void;
  effectiveArabic: boolean;
  prevChapter: CaptureSummary | null;
  nextChapter: CaptureSummary | null;
  onSelectChapter: (chapter: CaptureSummary) => void;
  onEditPage: (pageIdx: number) => void;
  onBackToSeries?: (seriesName: string) => void;
  savedPct?: number;
  onSaveReadingProgress?: (
    folder: string,
    payload: { pct: number; series?: string; title?: string; updated_at?: string }
  ) => void | Promise<void>;
  onMarkChapterRead?: () => void;
}

const PROGRESS_DEBOUNCE_MS = 1500;

export function WebtoonView({
  chapter,
  detail,
  scrollContainerRef,
  readingWidthPct,
  onChangeReadingWidthPct,
  gapless,
  onToggleGapless,
  autoScroll,
  onToggleAutoScroll,
  autoScrollSpeed,
  onChangeAutoScrollSpeed,
  effectiveArabic,
  prevChapter,
  nextChapter,
  onSelectChapter,
  onEditPage,
  onBackToSeries,
  savedPct,
  onSaveReadingProgress,
  onMarkChapterRead,
}: WebtoonViewProps) {
  const [curtainPages, setCurtainPages] = useState<Record<number, boolean>>({});
  const savedPctRef = useRef<number | undefined>(savedPct);
  const restoredForFolderRef = useRef<string | null>(null);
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
    savedPctRef.current = savedPct;
  }, [savedPct]);

  useEffect(() => {
    onSaveRef.current = onSaveReadingProgress;
  }, [onSaveReadingProgress]);

  useEffect(() => {
    if (chapter.read_confirmed_at) {
      confirmedRef.current = chapter.folder;
    }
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

  const scheduleProgressSave = useCallback(
    (pct: number) => {
      if (!chapter.folder) return;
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
    },
    [chapter.folder, chapter.series, chapter.title, flushPendingSave]
  );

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
    setCurtainPages({});
    confirmedRef.current = chapter.read_confirmed_at ? chapter.folder : null;
    restoredForFolderRef.current = null;
    if (!chapter.folder || !detail.images?.length) return;
    const timer = setTimeout(() => {
      const el = scrollContainerRef.current;
      if (!el || restoredForFolderRef.current === chapter.folder) return;
      restoredForFolderRef.current = chapter.folder;
      const pct = savedPctRef.current;
      if (typeof pct === 'number' && pct > 0) {
        const maxScroll = Math.max(0, el.scrollHeight - el.clientHeight);
        if (maxScroll > 0) {
          el.scrollTop = Math.round((Math.min(100, pct) / 100) * maxScroll);
        }
      } else {
        el.scrollTop = 0;
      }
    }, 120);
    return () => clearTimeout(timer);
  }, [chapter.folder, detail.images.length, scrollContainerRef]);

  return (
    /* Mode 1: Webtoon Reader (Vertical Scroll) */
    <div className="space-y-4">
      {/* Webtoon Sub-Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
        <div className="flex flex-wrap items-center gap-4">
          <label className="inline-flex items-center gap-2 text-slate-600 dark:text-slate-300">
            <SlidersHorizontal className="h-3.5 w-3.5 text-slate-400" aria-hidden="true" />
            <span className="whitespace-nowrap">Width</span>
            <input
              type="range"
              min={40}
              max={100}
              value={readingWidthPct}
              onChange={(e) => onChangeReadingWidthPct(Number(e.target.value))}
              aria-label="Reading width percentage"
              className="w-24 accent-indigo-600"
            />
            <span className="font-mono-tabular w-9 text-right">{readingWidthPct}%</span>
          </label>

          <button
            type="button"
            onClick={onToggleGapless}
            className={`px-2.5 py-1 rounded-md border text-xs font-medium transition-colors whitespace-nowrap ${
              gapless
                ? 'border-indigo-500/40 bg-indigo-500/10 text-indigo-700 dark:text-indigo-300'
                : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300'
            }`}
          >
            {gapless ? 'Gapless Strip' : 'Spaced Pages'}
          </button>
        </div>

        <div className="flex items-center gap-2.5">
          <button
            type="button"
            onClick={onToggleAutoScroll}
            className={`inline-flex items-center gap-1.5 px-3 py-1 rounded-md text-xs font-semibold transition-colors whitespace-nowrap ${
              autoScroll
                ? 'bg-emerald-600 text-white'
                : 'border border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
            }`}
          >
            {autoScroll ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            <span>{autoScroll ? 'Pause Auto-Scroll' : 'Auto-Scroll'}</span>
          </button>
          <label className="inline-flex items-center gap-1.5 text-slate-500 dark:text-slate-400">
            <span>Speed</span>
            <input
              type="range"
              min={1}
              max={6}
              value={autoScrollSpeed}
              onChange={(e) => onChangeAutoScrollSpeed(Number(e.target.value))}
              aria-label="Auto-scroll speed"
              className="w-16 accent-emerald-500"
            />
          </label>
        </div>
      </div>

      {/* Vertical Webtoon Canvas */}
      <div
        ref={scrollContainerRef}
        onScroll={(e) => {
          if (!chapter?.folder) return;
          const el = e.currentTarget;
          const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
          const pct = Math.min(100, Math.round((el.scrollTop / maxScroll) * 100));
          const atBottom =
            (el.scrollHeight > el.clientHeight + 80 && el.scrollTop + el.clientHeight >= el.scrollHeight - 150) ||
            pct >= 95;
          if (atBottom) {
            if (confirmedRef.current !== chapter.folder) {
              confirmedRef.current = chapter.folder;
              saveNow(100);
              onMarkChapterRead?.();
            } else {
              scheduleProgressSave(100);
            }
          } else {
            scheduleProgressSave(pct);
          }
        }}
        className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-950/5 dark:bg-[#07090e] py-4 px-2 sm:px-6 overflow-y-auto max-h-[calc(100vh-270px)]"
      >
        <div
          className={`mx-auto transition-[width] duration-150 ${gapless ? 'space-y-0' : 'space-y-5'}`}
          style={{ width: `${readingWidthPct}%`, maxWidth: '100%' }}
        >
          {detail.images.map((img, idx) => {
            const hasAr = Boolean(img.translated_url);
            const src = effectiveArabic && hasAr ? img.translated_url! : img.url;
            const isCurtain = Boolean(curtainPages[idx] && hasAr);

            return (
              <div key={`${img.filename}-${idx}`} className="relative group">
                {isCurtain ? (
                  <SplitCurtainViewer
                    originalUrl={img.url}
                    translatedUrl={img.translated_url!}
                    alt={`${detail.title} Page ${idx + 1}`}
                    className={gapless ? '' : 'rounded-lg shadow-xl'}
                  />
                ) : (
                  <img
                    src={src}
                    alt={`${detail.title} — Page ${idx + 1}`}
                    loading={idx < 4 ? 'eager' : 'lazy'}
                    decoding="async"
                    referrerPolicy="no-referrer"
                    className={`w-full h-auto block ${gapless ? '' : 'rounded-lg shadow-xl'}`}
                  />
                )}

                {/* Subtle per-page floating controls (always visible on touch, hover on desktop) */}
                <div className="absolute top-3 right-3 flex items-center gap-1.5 opacity-100 sm:opacity-0 sm:group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
                  <span className="px-2 py-1 rounded-md bg-black/75 text-[11px] font-mono-tabular text-white backdrop-blur-xs">
                    P.{idx + 1} {effectiveArabic && hasAr ? 'AR' : 'RAW'}
                  </span>
                  {hasAr && (
                    <button
                      type="button"
                      onClick={() =>
                        setCurtainPages((prev) => ({ ...prev, [idx]: !prev[idx] }))
                      }
                      className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-black/75 hover:bg-indigo-600 text-[11px] font-semibold text-white backdrop-blur-xs transition-colors"
                    >
                      <Columns2 className="h-3 w-3" aria-hidden="true" />
                      <span>{isCurtain ? 'Exit Split' : 'Split Compare'}</span>
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() => onEditPage(idx)}
                    className="inline-flex items-center gap-1 px-2 py-1 rounded-md bg-black/75 hover:bg-violet-600 text-[11px] font-semibold text-white backdrop-blur-xs transition-colors"
                  >
                    <ScanText className="h-3 w-3" aria-hidden="true" />
                    <span>Edit Bubbles</span>
                  </button>
                </div>
              </div>
            );
          })}
        </div>
      </div>

      {/* Floating Prev / Next Chapter Bar */}
      <div className="flex items-center justify-between gap-3 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] px-4 py-2.5">
        <button
          type="button"
          disabled={!prevChapter}
          onClick={() => {
            flushPendingSave();
            if (prevChapter) onSelectChapter(prevChapter);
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
            onClick={() => {
              saveNow(100);
              if (confirmedRef.current !== chapter.folder) {
                confirmedRef.current = chapter.folder;
                onMarkChapterRead?.();
              }
              onSelectChapter(nextChapter);
            }}
            className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold whitespace-nowrap"
          >
            <span>Next ({formatShortChapterBadge(nextChapter)})</span>
            <ArrowRight className="h-3.5 w-3.5" />
          </button>
        ) : (
          <button
            type="button"
            onClick={() => {
              saveNow(100);
              if (confirmedRef.current !== chapter.folder) {
                confirmedRef.current = chapter.folder;
                onMarkChapterRead?.();
              }
              onBackToSeries?.(extractSeriesName(chapter));
            }}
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
