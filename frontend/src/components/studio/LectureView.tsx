import { useCallback, useEffect, useRef, useState, type RefObject } from 'react';
import {
  ArrowLeft,
  Pause,
  Play,
  SlidersHorizontal,
  Sparkles,
} from 'lucide-react';
import type {
  CaptureDetail,
  CaptureSummary,
  PipelineJobEvent,
} from '../../types/scanflow';
import { extractSeriesName } from '../../utils/grouping';
import {
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
  formatShortChapterBadge,
} from '../../utils/chapterHelpers';
import type { PipelineRunOptions } from './PipelineBar';

export interface LectureViewProps {
  chapter: CaptureSummary;
  detail: CaptureDetail;
  scrollContainerRef: RefObject<HTMLDivElement | null>;
  readingWidthPct: number;
  onChangeReadingWidthPct: (val: number) => void;
  readerBrightness: number;
  onChangeReaderBrightness: (val: number) => void;
  readerBg: 'oled' | 'slate' | 'warm';
  onChangeReaderBg: (val: 'oled' | 'slate' | 'warm') => void;
  autoScroll: boolean;
  onToggleAutoScroll: () => void;
  autoScrollSpeed: number;
  onChangeAutoScrollSpeed: (val: number) => void;
  showArabic: boolean;
  effectiveArabic: boolean;
  onToggleArabic: () => void;
  activeJob: PipelineJobEvent | null;
  onRunPipeline: (opts: PipelineRunOptions) => void;
  prevChapter: CaptureSummary | null;
  nextChapter: CaptureSummary | null;
  onSelectChapter: (chapter: CaptureSummary) => void;
  onExitLecture: () => void;
  onBackToSeries?: (seriesName: string) => void;
  onMarkChapterRead?: () => void;
  savedPct?: number;
  onSaveReadingProgress?: (
    folder: string,
    payload: { pct: number; series?: string; title?: string; updated_at?: string }
  ) => void | Promise<void>;
}

const PROGRESS_DEBOUNCE_MS = 1500;

export function LectureView({
  chapter,
  detail,
  scrollContainerRef,
  readingWidthPct,
  onChangeReadingWidthPct,
  readerBrightness,
  onChangeReaderBrightness,
  readerBg,
  onChangeReaderBg,
  autoScroll,
  onToggleAutoScroll,
  autoScrollSpeed,
  onChangeAutoScrollSpeed,
  showArabic,
  effectiveArabic,
  onToggleArabic,
  activeJob,
  onRunPipeline,
  prevChapter,
  nextChapter,
  onSelectChapter,
  onExitLecture,
  onBackToSeries,
  onMarkChapterRead,
  savedPct,
  onSaveReadingProgress,
}: LectureViewProps) {
  const [lectureHudPinned, setLectureHudPinned] = useState(false);
  const [readProgress, setReadProgress] = useState(0);

  const savedPctRef = useRef<number | undefined>(savedPct);
  const restoredForFolderRef = useRef<string | null>(null);
  const confirmedRef = useRef<string | null>(chapter.read_confirmed_at ? chapter.folder : null);
  const saveTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const scrollRafRef = useRef<number | null>(null);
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

  // Flush pending progress on visibilitychange (hidden), beforeunload, and unmount/chapter switch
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
    const displaySeries = cleanSeriesDisplayName(chapter.series || extractSeriesName(chapter));
  const chapterBadge = formatShortChapterBadge(chapter);
  const displayTitle = cleanChapterDisplayName(chapter.title || chapter.folder);

  return () => {
      document.removeEventListener('visibilitychange', onVisibilityChange);
      window.removeEventListener('beforeunload', onBeforeUnload);
      if (scrollRafRef.current !== null) {
        cancelAnimationFrame(scrollRafRef.current);
        scrollRafRef.current = null;
      }
      flushPendingSave();
    };
  }, [chapter.folder, flushPendingSave]);

  // Reset per-chapter guards and restore saved scroll position from backend pct
  useEffect(() => {
    confirmedRef.current = chapter.read_confirmed_at ? chapter.folder : null;
    restoredForFolderRef.current = null;
    setReadProgress(0);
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
          setReadProgress(Math.min(100, Math.round(pct)));
        }
      } else {
        el.scrollTop = 0;
      }
    }, 120);
    const displaySeries = cleanSeriesDisplayName(chapter.series || extractSeriesName(chapter));
  const chapterBadge = formatShortChapterBadge(chapter);
  const displayTitle = cleanChapterDisplayName(chapter.title || chapter.folder);

  return () => clearTimeout(timer);
  }, [chapter.folder, detail.images.length, scrollContainerRef]);

  const handleConfirmAndNext = (target: CaptureSummary) => {
    saveNow(100);
    if (confirmedRef.current !== chapter.folder) {
      confirmedRef.current = chapter.folder;
      onMarkChapterRead?.();
    }
    onSelectChapter(target);
  };

  const handleFinishAndBackToSeries = () => {
    saveNow(100);
    if (confirmedRef.current !== chapter.folder) {
      confirmedRef.current = chapter.folder;
      onMarkChapterRead?.();
    }
    if (onBackToSeries) {
      onBackToSeries(extractSeriesName(chapter));
    } else {
      onExitLecture();
    }
  };

  const displaySeries = cleanSeriesDisplayName(chapter.series || extractSeriesName(chapter));
  const chapterBadge = formatShortChapterBadge(chapter);
  const displayTitle = cleanChapterDisplayName(chapter.title || chapter.folder);

  return (
    /* Pure Distraction-Free Lecture Mode: Eye-Care Themes, Brightness, Auto-Hide HUD & Live Turbo AR */
    <div
      ref={scrollContainerRef}
      onScroll={() => {
        if (!chapter?.folder) return;
        if (scrollRafRef.current !== null) return;
        scrollRafRef.current = requestAnimationFrame(() => {
          scrollRafRef.current = null;
          const el = scrollContainerRef.current;
          if (!el || !chapter?.folder) return;
          const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
          const pct = Math.min(100, Math.round((el.scrollTop / maxScroll) * 100));
          setReadProgress((prev) => (prev === pct ? prev : pct));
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
        });
      }}
      className={`fixed inset-0 z-50 overflow-y-auto transition-colors duration-200 ${
        readerBg === 'warm'
          ? 'bg-[#17130f]'
          : readerBg === 'slate'
            ? 'bg-[#0c0f17]'
            : 'bg-black'
      }`}
    >
      <div className="fixed top-0 left-0 right-0 h-0.5 z-30 bg-white/5 pointer-events-none">
        <div className="h-full bg-indigo-500 transition-[width] duration-150" style={{ width: `${readProgress}%` }} />
      </div>
      <div
        className={`sticky top-0 z-20 flex flex-wrap items-center justify-between gap-2.5 px-4 py-2 bg-black/85 backdrop-blur-md border-b border-white/10 transition-opacity duration-200 ${
          lectureHudPinned || activeJob?.status === 'running'
            ? 'opacity-100'
            : 'opacity-90 sm:opacity-10 hover:opacity-100 focus-within:opacity-100'
        }`}
      >
        <div className="flex items-center gap-2 min-w-0">
          <button
            type="button"
            onClick={() => {
              flushPendingSave();
              onExitLecture();
            }}
            className="shrink-0 inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-white text-xs font-semibold"
          >
            <ArrowLeft className="h-3.5 w-3.5" />
            <span>Quitter</span>
          </button>
          <span
            className="hidden sm:inline min-w-0 truncate max-w-[160px] lg:max-w-[240px] text-xs font-semibold text-slate-300"
            title={`${displaySeries} — ${displayTitle}`}
          >
            {displaySeries}
          </span>
          <span
            data-testid="lecture-chapter-badge"
            className="shrink-0 px-2 py-0.5 rounded-full bg-indigo-500/25 border border-indigo-400/35 text-indigo-200 font-mono-tabular text-[11px] font-bold whitespace-nowrap"
            title={displayTitle}
          >
            {chapterBadge}
          </span>
          <span className="shrink-0 px-2 py-0.5 rounded bg-white/10 font-mono-tabular text-[11px] text-slate-300">
            {readProgress}%
          </span>
        </div>

        {/* Width + Eye-Care Bg + Brightness + Auto-Scroll + AR/Original + Live Turbo AR */}
        <div className="flex flex-wrap items-center gap-2.5 text-xs text-slate-200">
          <label className="inline-flex items-center gap-1.5" title="Largeur des images (+/-)">
            <SlidersHorizontal className="h-3.5 w-3.5 text-slate-400" />
            <input
              type="range"
              min={25}
              max={100}
              value={readingWidthPct}
              onChange={(e) => onChangeReadingWidthPct(Number(e.target.value))}
              className="w-20 accent-indigo-500"
            />
            <span className="font-mono-tabular text-[11px] w-8">{readingWidthPct}%</span>
          </label>

          <label className="inline-flex items-center gap-1" title="Luminosité Confort Nuit">
            <span className="text-[11px] text-slate-400">☀</span>
            <input
              type="range"
              min={60}
              max={100}
              value={readerBrightness}
              onChange={(e) => onChangeReaderBrightness(Number(e.target.value))}
              className="w-14 accent-amber-400"
            />
          </label>

          <div className="inline-flex items-center rounded-md bg-white/10 p-0.5" title="Ambiance de lecture">
            {([
              { id: 'oled', label: 'OLED' },
              { id: 'slate', label: 'Nuit' },
              { id: 'warm', label: 'Chaud' },
            ] as const).map((bg) => (
              <button
                key={bg.id}
                type="button"
                onClick={() => onChangeReaderBg(bg.id)}
                className={`px-2 py-0.5 rounded text-[10px] font-semibold transition-colors ${
                  readerBg === bg.id ? 'bg-indigo-600 text-white' : 'text-slate-300 hover:text-white'
                }`}
              >
                {bg.label}
              </button>
            ))}
          </div>

          <button
            type="button"
            onClick={onToggleAutoScroll}
            className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-semibold transition-colors ${
              autoScroll
                ? 'bg-emerald-600 text-white'
                : 'bg-white/10 hover:bg-white/20 text-slate-200'
            }`}
          >
            {autoScroll ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
            <span className="hidden sm:inline">Scroll</span>
          </button>

          {autoScroll && (
            <input
              type="range"
              min={1}
              max={8}
              value={autoScrollSpeed}
              onChange={(e) => onChangeAutoScrollSpeed(Number(e.target.value))}
              aria-label="Vitesse Auto-Scroll"
              className="w-14 accent-emerald-500"
            />
          )}

          <button
            type="button"
            onClick={onToggleArabic}
            className="px-2.5 py-1 rounded-md bg-emerald-600/85 hover:bg-emerald-500 text-white font-semibold"
          >
            {showArabic ? 'AR' : 'RAW'}
          </button>

          {!chapter.has_typeset && activeJob?.status !== 'running' && (
            <button
              type="button"
              onClick={() =>
                onRunPipeline({ run_ocr: true, run_translate: true, run_typeset: true, resume: true, label: 'Turbo AR' })
              }
              className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-xs font-bold"
            >
              <Sparkles className="h-3 w-3" />
              <span>Turbo AR</span>
            </button>
          )}
          {activeJob?.status === 'running' && (
            <span className="px-2 py-1 rounded-md bg-indigo-500/25 text-indigo-200 font-mono-tabular text-[11px] font-semibold">
              AR {activeJob.pct}%
            </span>
          )}
        </div>

        <div className="flex items-center gap-1.5">
          {prevChapter && (
            <button
              type="button"
              onClick={() => {
                flushPendingSave();
                onSelectChapter(prevChapter);
              }}
              className="px-2.5 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-white text-xs font-semibold"
            >
              ← Préc.
            </button>
          )}
          {nextChapter ? (
            <button
              type="button"
              onClick={() => handleConfirmAndNext(nextChapter)}
              className="px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
            >
              Suiv. →
            </button>
          ) : (
            <button
              type="button"
              onClick={handleFinishAndBackToSeries}
              className="px-2.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white text-xs font-semibold"
            >
              Retour au manhwa
            </button>
          )}
        </div>
      </div>
      <div
        onClick={() => setLectureHudPinned((v) => !v)}
        className="mx-auto flex flex-col items-center pb-20 transition-[width] duration-150 cursor-pointer"
        style={{
          width: `${readingWidthPct}%`,
          maxWidth: '100%',
          filter: `${readerBrightness < 100 ? `brightness(${readerBrightness}%)` : ''} ${readerBg === 'warm' ? 'sepia(12%)' : ''}`.trim() || undefined,
        }}
      >
        {detail.images.map((img, idx) => {
          const displaySrc = effectiveArabic && img.translated_url ? img.translated_url : img.url;
          const displaySeries = cleanSeriesDisplayName(chapter.series || extractSeriesName(chapter));
  const chapterBadge = formatShortChapterBadge(chapter);
  const displayTitle = cleanChapterDisplayName(chapter.title || chapter.folder);

  return (
            <img
              key={`${img.filename}-${idx}`}
              src={displaySrc}
              alt={`Page ${idx + 1}`}
              loading={idx < 4 ? 'eager' : 'lazy'}
              decoding="async"
              className="w-full block select-none"
            />
          );
        })}
        <div className="w-full py-10 flex flex-col items-center gap-3 text-slate-300">
          <span className="text-xs">Fin du chapitre · {displayTitle}</span>
          {nextChapter ? (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                handleConfirmAndNext(nextChapter);
              }}
              className="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-semibold"
            >
              Chapitre suivant → ({formatShortChapterBadge(nextChapter)})
            </button>
          ) : (
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                handleFinishAndBackToSeries();
              }}
              className="px-5 py-2.5 rounded-xl bg-emerald-600 hover:bg-emerald-500 text-white text-sm font-semibold"
            >
              Retour au manhwa
            </button>
          )}
          <span className="text-[10px] text-slate-500">
            Raccourcis: J/K défiler · A arabe/original · S auto-scroll · F plein écran · N/P chapitre · +/- taille
          </span>
        </div>
      </div>
    </div>
  );
}
