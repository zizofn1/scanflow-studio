import { AlertTriangle, BookOpen, Heart, RefreshCw, Search } from 'lucide-react';
import type { CaptureSummary, SeriesGroup, StudioViewMode } from '../../types/scanflow';
import { CATALOG_TAG_TO_LIBRARY_LABEL } from '../../utils/grouping';
import { cleanSeriesDisplayName, formatShortChapterBadge } from '../../utils/chapterHelpers';
import { getCategoryMeta } from '../../utils/categories';
import { getCaptureThumbUrl } from '../../services/api';
import { CoverImage } from '../CoverImage';

function getChapterShortStatus(c: CaptureSummary): { label: string; tone: 'emerald' | 'indigo' | 'amber' | 'slate' } {
  if (c.has_typeset) return { label: 'AR ✓', tone: 'emerald' };
  if (c.has_translation) return { label: 'Traduit', tone: 'indigo' };
  if (c.has_ocr) return { label: 'OCR', tone: 'amber' };
  return { label: 'Raw', tone: 'slate' };
}

export interface SeriesGridProps {
  groups: SeriesGroup[];
  totalCapturesCount: number;
  loading: boolean;
  error?: string | null;
  favorites: Record<string, number>;
  onlineUpdates: Record<string, { online_latest_ch: number; local_max_ch: number; has_new: boolean }>;
  seriesTags: Record<string, string>;
  readChapters?: Set<string>;
  onRetry?: () => void | Promise<void>;
  onGoToDiscover: () => void;
  onSelectSeries: (seriesId: string) => void;
  onToggleFavorite: (series: SeriesGroup) => void;
  onOpenChapter: (capture: CaptureSummary, autoRun?: boolean, openMode?: StudioViewMode) => void;
}

export function SeriesGrid({
  groups,
  totalCapturesCount,
  loading,
  error,
  favorites,
  onlineUpdates,
  seriesTags,
  readChapters,
  onRetry,
  onGoToDiscover,
  onSelectSeries,
  onToggleFavorite,
  onOpenChapter,
}: SeriesGridProps) {
  if (loading) {
    return (
      <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-6 gap-4 sm:gap-5">
        {Array.from({ length: 6 }).map((_, i) => (
          <div key={i} className="space-y-2.5 animate-pulse">
            <div className="aspect-[2/3] rounded-xl bg-slate-200 dark:bg-[#1a2030]" />
            <div className="h-4 w-3/4 rounded bg-slate-200 dark:bg-[#1a2030]" />
            <div className="h-7 w-full rounded bg-slate-200 dark:bg-[#1a2030]" />
          </div>
        ))}
      </div>
    );
  }

  if (error) {
    return (
      <div className="rounded-xl border border-rose-500/30 bg-rose-500/5 py-16 px-6 text-center">
        <AlertTriangle className="h-9 w-9 mx-auto text-rose-500 mb-3" aria-hidden="true" />
        <h2 className="text-base font-semibold text-slate-900 dark:text-white">
          Backend local inaccessible
        </h2>
        <p className="text-xs text-rose-700 dark:text-rose-300 mt-1 max-w-md mx-auto">
          {error}
        </p>
        <p className="text-[11px] text-slate-500 dark:text-slate-400 mt-1 max-w-md mx-auto">
          Démarrez le serveur FastAPI sur <code className="font-mono-tabular">http://127.0.0.1:8000</code> puis réessayez.
        </p>
        <button
          type="button"
          onClick={() => onRetry?.()}
          className="mt-4 inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-rose-600 hover:bg-rose-500 text-white text-xs font-semibold transition-colors"
        >
          <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Retry</span>
        </button>
      </div>
    );
  }

  if (groups.length === 0) {
    return (
      <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] bg-white/50 dark:bg-[#131722]/50 py-16 px-6 text-center">
        <BookOpen className="h-9 w-9 mx-auto text-slate-400 dark:text-slate-500 mb-3" aria-hidden="true" />
        <h2 className="text-base font-semibold text-slate-900 dark:text-white">
          {totalCapturesCount === 0 ? 'Your library is empty' : 'No matching Manhwa found'}
        </h2>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-sm mx-auto">
          {totalCapturesCount === 0
            ? 'Discover and extract chapters from Webtoons, Naver KR, or MangaDex to start your library.'
            : 'Try clearing your filters or discover and extract new chapters from Webtoons, Naver KR, or MangaDex.'}
        </p>
        <button
          type="button"
          onClick={onGoToDiscover}
          className="mt-4 inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition-colors"
        >
          <Search className="h-3.5 w-3.5" aria-hidden="true" />
          <span>Discover & Extract</span>
        </button>
      </div>
    );
  }

  /* Responsive 2:3 vertical poster grid: 2 cols mobile -> 6 cols desktop */
  return (
    <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4 sm:gap-5">
      {groups.map((series) => {
        // Red border ONLY when ALL chapters in this series have been read in Lecture mode
        const seriesRead = series.chapters.length > 0 && series.chapters.every((c) => readChapters?.has(c.folder));
        const isFav = series.id in favorites;
        const upd = onlineUpdates[series.id];
        const hasNew = Boolean(isFav && upd && upd.has_new);
        const seriesTag =
          seriesTags[series.id] ||
          (series.catalogTag ? CATALOG_TAG_TO_LIBRARY_LABEL[series.catalogTag] || series.catalogTag : '');
        const catMeta = getCategoryMeta(series.category);
        return (
          <article key={series.id} className="group flex flex-col relative">
            {/* Heart favorite button on poster corner */}
            <button
              type="button"
              onClick={(e) => {
                e.stopPropagation();
                onToggleFavorite(series);
              }}
              title={isFav ? 'Retirer des favoris' : 'Suivre (badge NEW sur nouveau chapitre)'}
              className="absolute top-2.5 right-2.5 z-10 p-1.5 rounded-full bg-black/60 hover:bg-black/80 backdrop-blur-sm transition-colors"
            >
              <Heart className={`h-3.5 w-3.5 ${isFav ? 'fill-rose-500 text-rose-500' : 'text-white/80'}`} />
            </button>

            {/* 2:3 Poster Button */}
            <button
              type="button"
              onClick={() => onSelectSeries(series.id)}
              className={`relative aspect-[2/3] w-full overflow-hidden rounded-xl border bg-slate-100 dark:bg-[#131722] text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-indigo-500 ${
                seriesRead
                  ? 'border-2 border-rose-500 ring-2 ring-rose-500/35'
                  : 'border-slate-200 dark:border-[#23293a]'
              }`}
            >
              <CoverImage
                src={getCaptureThumbUrl(series.coverUrl, 360)}
                alt={series.name}
                fallbackTitle={series.name}
                className="h-full w-full object-cover transition-transform duration-300 ease-out group-hover:scale-[1.04]"
              />
              {/* Scrim overlay for contrast */}
              <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-black/15 to-black/35 pointer-events-none" />

              {/* Top corner metadata */}
              <div className="absolute top-2.5 left-2.5 right-10 flex flex-wrap items-center gap-1.5 text-[11px] font-semibold tracking-wide text-white">
                <span className="px-1.5 py-0.5 rounded bg-black/60 backdrop-blur-sm font-mono-tabular">
                  {series.lang}
                </span>
                <span className="px-1.5 py-0.5 rounded bg-black/60 backdrop-blur-sm font-mono-tabular">
                  {series.totalChapters} ch
                </span>
                {hasNew && (
                  <span className="px-1.5 py-0.5 rounded bg-rose-600 text-white text-[10px] font-extrabold tracking-wider shadow-sm">
                    NEW{upd?.online_latest_ch ? ` · ${upd.online_latest_ch}` : ''}
                  </span>
                )}
                {catMeta && (
                  <span
                    className={`px-1.5 py-0.5 rounded border text-[9px] font-bold backdrop-blur-sm ${catMeta.badgeClass}`}
                  >
                    {catMeta.shortLabel}
                  </span>
                )}
              </div>

              {/* Bottom hover prompt */}
              <div className="absolute bottom-2.5 inset-x-2.5 flex items-center justify-between text-[11px] text-slate-200 opacity-90">
                <span className="tabular-nums">
                  {series.totalChapters > 0
                    ? `${series.translatedCount}/${series.totalChapters} AR`
                    : '0 local'}
                </span>
                {seriesTag ? (
                  <span className="px-1.5 py-0.5 rounded bg-indigo-600/85 text-white text-[10px] font-semibold">
                    {seriesTag}
                  </span>
                ) : series.inDatasetCount > 0 ? (
                  <span className="text-violet-300 font-medium">Dataset</span>
                ) : null}
              </div>
            </button>

            {/* 2-line Manhwa title */}
            <button
              type="button"
              onClick={() => onSelectSeries(series.id)}
              className={`mt-2.5 text-left text-[13px] font-bold leading-snug line-clamp-2 min-h-[2.3rem] transition-colors ${
                seriesRead
                  ? 'text-rose-500 dark:text-rose-400 hover:text-rose-400'
                  : 'text-slate-900 dark:text-slate-100 hover:text-indigo-600 dark:hover:text-indigo-400'
              }`}
            >
              {cleanSeriesDisplayName(series.name)}
            </button>

            {/* Latest 2 clickable chapters */}
            <div className="mt-2 space-y-1.5">
              {series.latestChapters.length === 0 ? (
                <button
                  type="button"
                  onClick={() => onSelectSeries(series.id)}
                  className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border border-dashed border-slate-300 dark:border-[#2a3146] bg-white/70 dark:bg-[#131722]/70 hover:border-indigo-500/60 hover:bg-slate-50 dark:hover:bg-[#1a2030] transition-colors text-left"
                >
                  <span className="text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 truncate">
                    Chapitres distants →
                  </span>
                </button>
              ) : (
                series.latestChapters.map((chap) => {
                  const st = getChapterShortStatus(chap);
                  const statusTone =
                    st.tone === 'emerald'
                      ? 'text-emerald-600 dark:text-emerald-400'
                      : st.tone === 'indigo'
                        ? 'text-indigo-600 dark:text-indigo-400'
                        : st.tone === 'amber'
                          ? 'text-amber-600 dark:text-amber-400'
                          : 'text-slate-500 dark:text-slate-400';

                  return (
                    <button
                      key={chap.folder}
                      type="button"
                      onClick={() => onOpenChapter(chap, false)}
                      className="w-full flex items-center justify-between gap-2 px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-[#23293a] bg-white dark:bg-[#131722] hover:border-indigo-500/50 hover:bg-slate-50 dark:hover:bg-[#1a2030] transition-colors text-left"
                    >
                      <span
                        className={`text-[11px] font-semibold truncate font-mono-tabular ${
                          readChapters?.has(chap.folder)
                            ? 'text-rose-500 dark:text-rose-400'
                            : 'text-slate-700 dark:text-slate-200'
                        }`}
                      >
                        {formatShortChapterBadge(chap)}
                      </span>
                      <span className={`text-[10px] font-bold whitespace-nowrap shrink-0 ${statusTone}`}>
                        {st.label}
                      </span>
                    </button>
                  );
                })
              )}
            </div>
          </article>
        );
      })}
    </div>
  );
}
