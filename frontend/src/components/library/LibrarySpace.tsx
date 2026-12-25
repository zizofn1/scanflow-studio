import { useCallback, useEffect, useMemo, useState } from 'react';
import { Cloud, Eye, EyeOff, Lock, Search } from 'lucide-react';
import type {
  CaptureSummary,
  CatalogTagEntry,
  GlossaryMode,
  LangCode,
  OpenChapterOptions,
  PersistedLibrarySeries,
  RecentReadItem,
  SeriesGroup,
  StudioViewMode,
} from '../../types/scanflow';
import { LANG_FILTER_OPTIONS } from '../../utils/lang';
import {
  DATASET_CATEGORIES,
  UNCATEGORIZED_ID,
  UNCATEGORIZED_LABEL,
  type CategoryFilterValue,
} from '../../utils/categories';
import {
  CATALOG_TAG_TO_LIBRARY_LABEL,
  filterSeriesGroups,
  isAdultSeries,
  mergeLibrarySeries,
  normalizeSeriesKey,
  parseChapterNumber,
  type DatasetFilterMode,
} from '../../utils/grouping';
import {
  API_BASE,
  checkSeriesUpdates,
  deleteLibrarySeries,
  fetchCachedMangaChapters,
  fetchCatalogTags,
  fetchGDriveStatus,
  fetchLibrarySeries,
  fetchRemoteSeriesChapters,
  lockAllCaptures,
} from '../../services/api';
import {
  deriveCanonicalSeriesUrl,
  isKnownCloudflareUrl,
  sanitizeSynopsis,
} from '../../utils/extensionBridge';
import { resolveBackendUrl } from '../../services/http';
import { ContinueShelf } from './ContinueShelf';
import { SERIES_TAGS, SeriesDetail } from './SeriesDetail';
import { SeriesGrid } from './SeriesGrid';

const resolveTagCoverUrl = (rawCover: string, sourceUrl: string): string => {
  if (!rawCover) return '';
  if (rawCover.startsWith('/proxy-img') || rawCover.startsWith('/api/')) {
    return resolveBackendUrl(rawCover);
  }
  if (rawCover.includes('/proxy-img?')) return rawCover;
  if (rawCover.startsWith('http://') || rawCover.startsWith('https://')) {
    return `${API_BASE}/proxy-img?url=${encodeURIComponent(rawCover)}&referer=${encodeURIComponent(sourceUrl || rawCover)}`;
  }
  return resolveBackendUrl(rawCover);
};

interface LibrarySpaceProps {
  captures: CaptureSummary[];
  localSeriesGroups?: SeriesGroup[];
  loading: boolean;
  error?: string | null;
  onRetry?: () => void | Promise<void>;
  selectedSeriesId: string | null;
  onSelectSeries: (seriesId: string | null) => void;
  onOpenChapter: (
    capture: CaptureSummary,
    autoRun?: boolean,
    openMode?: StudioViewMode,
    options?: OpenChapterOptions
  ) => void;
  onDeleteChapter: (folder: string) => void | Promise<void>;
  onAddToDataset: (folder: string) => void | Promise<void>;
  onBatchOcr: (folders: string[]) => Promise<void>;
  onSeriesAutoAll?: (
    folders: string[],
    seriesName: string,
    resume?: boolean,
    glossaryMode?: GlossaryMode
  ) => Promise<void>;
  onOpenJobs?: () => void;
  readChapters?: Set<string>;
  onUnmarkChapterRead?: (folder: string) => void;
  onGoToDiscover: () => void;
  onOpenSettings?: () => void;
  onCaptureImported?: (capture: CaptureSummary) => void;
  onRefreshCaptures?: () => void | Promise<void>;
  libraryMetaVersion?: number;
  recentReads?: RecentReadItem[];
  onDismissRecentSeries?: (folders: string[]) => void;
  onNotify?: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
}

export function LibrarySpace({
  captures,
  localSeriesGroups,
  loading,
  error,
  onRetry,
  selectedSeriesId,
  onSelectSeries,
  onOpenChapter,
  onDeleteChapter,
  onAddToDataset,
  onBatchOcr,
  onSeriesAutoAll,
  onOpenJobs,
  readChapters,
  onUnmarkChapterRead,
  onGoToDiscover,
  onOpenSettings,
  onCaptureImported,
  onRefreshCaptures,
  libraryMetaVersion = 0,
  recentReads = [],
  onDismissRecentSeries,
  onNotify,
}: LibrarySpaceProps) {
  const [query, setQuery] = useState('');
  const [langFilter, setLangFilter] = useState<'ALL' | LangCode>('ALL');
  const [categoryFilter, setCategoryFilter] = useState<CategoryFilterValue>('ALL');
  const [datasetFilter, setDatasetFilter] = useState<DatasetFilterMode>('all');
  const [tagFilter, setTagFilter] = useState<string>('ALL');
  const [showAdult, setShowAdult] = useState<boolean>(() => {
    try {
      return localStorage.getItem('scanflow_show_adult_library') === 'true';
    } catch {
      return false;
    }
  });
  const toggleShowAdult = () => {
    setShowAdult((prev) => {
      const next = !prev;
      try {
        localStorage.setItem('scanflow_show_adult_library', String(next));
      } catch {
        // ignore
      }
      return next;
    });
  };
  const [seriesTags, setSeriesTags] = useState<Record<string, string>>(() => {
    try {
      return JSON.parse(localStorage.getItem('scanflow_series_tags') || '{}');
    } catch {
      return {};
    }
  });
  const [favorites, setFavorites] = useState<Record<string, number>>(() => {
    try {
      return JSON.parse(localStorage.getItem('scanflow_series_favorites') || '{}');
    } catch {
      return {};
    }
  });
  const [onlineUpdates, setOnlineUpdates] = useState<
    Record<string, { online_latest_ch: number; local_max_ch: number; has_new: boolean }>
  >({});
  const [persistedSeries, setPersistedSeries] = useState<PersistedLibrarySeries[]>([]);
  const [catalogTags, setCatalogTags] = useState<Record<string, CatalogTagEntry>>({});
  const [lockBusy, setLockBusy] = useState(false);
  const [driveStatus, setDriveStatus] = useState<{ installed: boolean; has_credentials: boolean; authorized: boolean }>({
    installed: false,
    has_credentials: false,
    authorized: false,
  });

  const refreshLibraryMetadata = useCallback(async () => {
    const [seriesRes, tagsRes] = await Promise.allSettled([
      fetchLibrarySeries(true),
      fetchCatalogTags(),
    ]);
    if (seriesRes.status === 'fulfilled') setPersistedSeries(seriesRes.value);
    if (tagsRes.status === 'fulfilled') setCatalogTags(tagsRes.value);
  }, []);

  useEffect(() => {
    fetchGDriveStatus().then(setDriveStatus).catch(() => {});
  }, []);

  useEffect(() => {
    void refreshLibraryMetadata();
  }, [libraryMetaVersion, refreshLibraryMetadata]);

  const handleRemoveFromLibrary = useCallback(
    async (series: SeriesGroup) => {
      try {
        await deleteLibrarySeries(series.name);
        await refreshLibraryMetadata();
        onSelectSeries(null);
        onNotify?.('Série retirée', `"${series.name}" a été retirée de la bibliothèque.`, 'info');
      } catch (err) {
        onNotify?.(
          'Erreur suppression',
          err instanceof Error ? err.message : 'Impossible de retirer cette série.',
          'error'
        );
      }
    },
    [onNotify, onSelectSeries, refreshLibraryMetadata]
  );

  const setSeriesTag = (seriesId: string, tag: string) => {
    setSeriesTags((prev) => {
      const next = { ...prev };
      if (!tag) delete next[seriesId];
      else next[seriesId] = tag;
      try {
        localStorage.setItem('scanflow_series_tags', JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const toggleFavorite = (series: SeriesGroup) => {
    setFavorites((prev) => {
      const next = { ...prev };
      if (series.id in next) {
        delete next[series.id];
      } else {
        next[series.id] = series.totalChapters;
      }
      try {
        localStorage.setItem('scanflow_series_favorites', JSON.stringify(next));
      } catch {
        // ignore
      }
      return next;
    });
  };

  const seriesGroups = useMemo(
    () =>
      mergeLibrarySeries(
        captures,
        persistedSeries,
        catalogTags,
        resolveTagCoverUrl,
        localSeriesGroups
      ),
    [captures, persistedSeries, catalogTags, localSeriesGroups]
  );

  const adultSeriesKeys = useMemo(() => {
    const set = new Set<string>();
    for (const g of seriesGroups) {
      if (isAdultSeries(g)) {
        set.add(normalizeSeriesKey(g.name));
      }
    }
    return set;
  }, [seriesGroups]);

  // Check online for newer chapters on hearted (♥) series (cached 10min & deferred after mount)
  useEffect(() => {
    const favIds = Object.keys(favorites);
    if (favIds.length === 0 || seriesGroups.length === 0) return;
    const payload = seriesGroups
      .filter((g) => g.id in favorites)
      .map((g) => {
        const localMax = Math.max(0, ...g.chapters.map((c) => parseChapterNumber(c.chapter, c.title)));
        const sampleUrl = g.chapters.find((c) => c.url)?.url || g.sourceUrl || '';
        return {
          series_id: g.id,
          series_name: g.name,
          url: sampleUrl,
          local_max_ch: localMax,
        };
      })
      .filter((x) => x.url);
    if (payload.length === 0) return;

    const CACHE_KEY = 'scanflow_online_updates_cache';
    const CACHE_TTL_MS = 10 * 60 * 1000;
    try {
      const raw = sessionStorage.getItem(CACHE_KEY);
      if (raw) {
        const parsed = JSON.parse(raw) as { ts?: number; data?: Record<string, { online_latest_ch: number; local_max_ch: number; has_new: boolean }> };
        if (parsed.ts && Date.now() - parsed.ts < CACHE_TTL_MS && parsed.data) {
          setOnlineUpdates(parsed.data);
          return;
        }
      }
    } catch {
      // ignore storage errors
    }

    let alive = true;
    const timer = setTimeout(() => {
      checkSeriesUpdates(payload).then((upd) => {
        if (alive && upd) {
          setOnlineUpdates(upd);
          try {
            sessionStorage.setItem(CACHE_KEY, JSON.stringify({ ts: Date.now(), data: upd }));
          } catch {
            // ignore quota errors
          }
        }
      });
    }, 2500);
    return () => {
      alive = false;
      clearTimeout(timer);
    };
  }, [favorites, seriesGroups]);

  const filteredGroups = useMemo(() => {
    let base = filterSeriesGroups(seriesGroups, query, langFilter, datasetFilter, categoryFilter);
    if (!showAdult) base = base.filter((g) => !isAdultSeries(g));
    if (tagFilter === 'ALL') return base;
    if (tagFilter === 'FAV') return base.filter((g) => g.id in favorites);
    return base.filter((g) => {
      const localTag = seriesTags[g.id];
      const mappedCatalogTag = g.catalogTag ? CATALOG_TAG_TO_LIBRARY_LABEL[g.catalogTag] : '';
      return localTag === tagFilter || mappedCatalogTag === tagFilter;
    });
  }, [seriesGroups, query, langFilter, datasetFilter, categoryFilter, showAdult, tagFilter, favorites, seriesTags]);

  const activeSeries: SeriesGroup | null = useMemo(
    () => (selectedSeriesId ? seriesGroups.find((g) => g.id === selectedSeriesId) || null : null),
    [seriesGroups, selectedSeriesId]
  );

  const [seriesSynopses, setSeriesSynopses] = useState<Record<string, string>>(() => {
    try {
      return JSON.parse(localStorage.getItem('scanflow_series_synopsis') || '{}');
    } catch {
      return {};
    }
  });

  useEffect(() => {
    if (!activeSeries) return;
    if (sanitizeSynopsis(activeSeries.synopsis) || sanitizeSynopsis(seriesSynopses[activeSeries.id])) return;
    const sampleUrl = activeSeries.chapters.find((c) => c.url)?.url || activeSeries.sourceUrl || '';
    if (!sampleUrl) return;
    const canonicalUrl = deriveCanonicalSeriesUrl(sampleUrl) || sampleUrl;
    let alive = true;
    const persistSynopsis = (raw: string) => {
      const clean = sanitizeSynopsis(raw);
      if (alive && clean) {
        setSeriesSynopses((prev) => {
          const next = { ...prev, [activeSeries.id]: clean };
          try {
            localStorage.setItem('scanflow_series_synopsis', JSON.stringify(next));
          } catch {
            // ignore
          }
          return next;
        });
      }
    };
    fetchCachedMangaChapters(canonicalUrl)
      .then((cached) => {
        if (!alive) return;
        const cachedText = sanitizeSynopsis(cached.synopsis || cached.description || '');
        if (cachedText) {
          persistSynopsis(cachedText);
          return;
        }
        if (isKnownCloudflareUrl(canonicalUrl)) return;
        return fetchRemoteSeriesChapters(activeSeries.name, canonicalUrl).then((res) => {
          persistSynopsis(res.synopsis || res.description || '');
        });
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [activeSeries, seriesSynopses]);

  // Level 2: Manhwa Detail & Chapter List
  if (activeSeries) {
    return (
      <SeriesDetail
        key={activeSeries.id}
        series={activeSeries}
        synopsis={sanitizeSynopsis(activeSeries.synopsis || seriesSynopses[activeSeries.id]) || undefined}
        isFavorite={activeSeries.id in favorites}
        seriesTag={
          seriesTags[activeSeries.id] ||
          (activeSeries.catalogTag ? CATALOG_TAG_TO_LIBRARY_LABEL[activeSeries.catalogTag] || '' : '')
        }
        readChapters={readChapters}
        onBack={() => onSelectSeries(null)}
        onToggleFavorite={toggleFavorite}
        onSetSeriesTag={setSeriesTag}
        onOpenChapter={onOpenChapter}
        onDeleteChapter={onDeleteChapter}
        onAddToDataset={onAddToDataset}
        onBatchOcr={onBatchOcr}
        onSeriesAutoAll={onSeriesAutoAll}
        onOpenJobs={onOpenJobs}
        onUnmarkChapterRead={onUnmarkChapterRead}
        onCaptureImported={onCaptureImported}
        onRefreshCaptures={async () => {
          await onRefreshCaptures?.();
          await refreshLibraryMetadata();
        }}
        onRemoveFromLibrary={handleRemoveFromLibrary}
        onNotify={onNotify}
      />
    );
  }

  // Level 1: Manhwa Poster Grid
  return (
    <div className="space-y-6">
      {/* Library Toolbar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
        <div>
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white">
            Ma Bibliothèque Manhwa
          </h1>
          <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5 tabular-nums">
            {seriesGroups.length} series · {captures.length} captured chapters ready for Arabic scanlation
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2.5">
          <button
            type="button"
            onClick={toggleShowAdult}
            aria-label="Toggle hidden series"
            className={`inline-flex items-center justify-center p-2 rounded-lg border transition-colors ${
              showAdult
                ? 'border-orange-500/60 bg-orange-500/15 text-orange-400 hover:bg-orange-500/25'
                : 'border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-500 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
            }`}
          >
            {showAdult ? <Eye className="h-4 w-4" aria-hidden="true" /> : <EyeOff className="h-4 w-4" aria-hidden="true" />}
          </button>

          {driveStatus.authorized && (
            <button
              type="button"
              onClick={() => onOpenSettings?.()}
              title="Google Drive connecté — gérer dans Paramètres"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 text-xs font-semibold rounded-lg border border-sky-500/40 bg-sky-500/15 text-sky-600 dark:text-sky-300 hover:bg-sky-500/25 transition-colors whitespace-nowrap"
            >
              <Cloud className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Drive ✓</span>
            </button>
          )}

          <button
            type="button"
            disabled={lockBusy || captures.length === 0}
            onClick={async () => {
              setLockBusy(true);
              try {
                const res = await lockAllCaptures();
                onNotify?.(
                  'Coffre verrouillé',
                  `${res.locked_chapters} chapitre(s) chiffré(s) sur le disque.`,
                  'success'
                );
              } catch (err) {
                onNotify?.(
                  'Échec du verrouillage',
                  err instanceof Error ? err.message : 'Impossible de verrouiller les captures.',
                  'error'
                );
              } finally {
                setLockBusy(false);
              }
            }}
            title="Chiffrer et verrouiller tous les chapitres et JSON sur le PC"
            className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium rounded-lg border border-emerald-500/30 bg-emerald-500/10 text-emerald-600 dark:text-emerald-300 hover:bg-emerald-500/20 disabled:opacity-50 transition-colors whitespace-nowrap"
          >
            <Lock className="h-3.5 w-3.5" aria-hidden="true" />
            <span>{lockBusy ? 'Locking...' : 'Lock Vault'}</span>
          </button>
          <select
            aria-label="Filter by reading tag"
            value={tagFilter}
            onChange={(e) => setTagFilter(e.target.value)}
            className="px-2.5 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200"
          >
            <option value="ALL">Tags: Tous</option>
            <option value="FAV">♥ Suivis</option>
            {SERIES_TAGS.map((t) => (
              <option key={t} value={t}>
                {t}
              </option>
            ))}
          </select>

          <select
            aria-label="Filter by dataset category"
            value={categoryFilter}
            onChange={(e) => setCategoryFilter(e.target.value as CategoryFilterValue)}
            className="px-2.5 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200"
          >
            <option value="ALL">Catégorie: Toutes</option>
            <option value={UNCATEGORIZED_ID}>{UNCATEGORIZED_LABEL}</option>
            {DATASET_CATEGORIES.map((cat) => (
              <option key={cat.id} value={cat.id}>
                {cat.label}
              </option>
            ))}
          </select>

          {/* Search filter */}
          <div className="relative flex-1 sm:flex-initial min-w-[210px]">
            <Search
              className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none"
              aria-hidden="true"
            />
            <input
              type="search"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Filter library..."
              aria-label="Filter library series"
              className="w-full pl-9 pr-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            />
          </div>

          {/* Language segmented filter */}
          <div
            role="group"
            aria-label="Filter by language"
            className="inline-flex items-center p-1 rounded-lg bg-slate-200/70 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a]"
          >
            {LANG_FILTER_OPTIONS.map((lang) => (
              <button
                key={lang}
                type="button"
                onClick={() => setLangFilter(lang)}
                className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                  langFilter === lang
                    ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                }`}
              >
                {lang === 'ALL' ? 'All' : lang}
              </button>
            ))}
          </div>

          {/* Dataset status filter */}
          <select
            aria-label="Filter by dataset status"
            value={datasetFilter}
            onChange={(e) => setDatasetFilter(e.target.value as DatasetFilterMode)}
            className="px-3 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
          >
            <option value="all">Dataset: All</option>
            <option value="in_dataset">In Dataset ✓</option>
            <option value="not_in_dataset">Missing Dataset</option>
          </select>
        </div>
      </div>

      {/* Continue Reading Shelf */}
      {!loading && !error && (
        <ContinueShelf
          captures={captures}
          recentReads={recentReads}
          showAdultLibrary={showAdult}
          adultSeriesKeys={adultSeriesKeys}
          onDismissRecentSeries={onDismissRecentSeries}
          onOpenChapter={onOpenChapter}
        />
      )}

      {/* Poster Grid / Skeleton / Error / Empty */}
      <SeriesGrid
        groups={filteredGroups}
        totalCapturesCount={captures.length}
        loading={loading}
        error={error}
        favorites={favorites}
        onlineUpdates={onlineUpdates}
        seriesTags={seriesTags}
        readChapters={readChapters}
        onRetry={onRetry}
        onGoToDiscover={onGoToDiscover}
        onSelectSeries={onSelectSeries}
        onToggleFavorite={toggleFavorite}
        onOpenChapter={onOpenChapter}
      />
    </div>
  );
}
