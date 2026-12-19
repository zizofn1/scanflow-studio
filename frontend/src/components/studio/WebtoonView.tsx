import { useEffect, useState, type RefObject } from 'react';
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
import { confirmChapterRead } from '../../services/api';
import { formatChapterLabel } from '../../utils/grouping';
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
}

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
}: WebtoonViewProps) {
  const [curtainPages, setCurtainPages] = useState<Record<number, boolean>>({});

  useEffect(() => {
    setCurtainPages({});
  }, [chapter.folder]);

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
                    referrerPolicy="no-referrer"
                    className={`w-full h-auto block ${gapless ? '' : 'rounded-lg shadow-xl'}`}
                  />
                )}

                {/* Subtle per-page floating controls on hover */}
                <div className="absolute top-3 right-3 flex items-center gap-1.5 opacity-0 group-hover:opacity-100 focus-within:opacity-100 transition-opacity">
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
          onClick={() => prevChapter && onSelectChapter(prevChapter)}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-xs font-semibold text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40 whitespace-nowrap"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>{prevChapter ? `Prev (${formatChapterLabel(prevChapter)})` : 'No Previous Chapter'}</span>
        </button>

        <span className="text-xs font-mono-tabular text-slate-500 dark:text-slate-400">
          {detail.images.length} pages · {effectiveArabic ? 'Arabic Typeset' : 'Original Source'}
        </span>

        <button
          type="button"
          disabled={!nextChapter}
          onClick={() => {
            if (!nextChapter) return;
            confirmChapterRead(chapter.folder, false);
            onSelectChapter(nextChapter);
          }}
          className="inline-flex items-center gap-2 px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold disabled:opacity-40 whitespace-nowrap"
        >
          <span>{nextChapter ? `Next (${formatChapterLabel(nextChapter)})` : 'Latest Chapter'}</span>
          <ArrowRight className="h-3.5 w-3.5" />
        </button>
      </div>
    </div>
  );
}
