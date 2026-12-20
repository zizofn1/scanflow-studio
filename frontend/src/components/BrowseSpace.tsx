import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  Activity,
  Bookmark,
  ChevronLeft,
  ChevronRight,
  Compass,
  Flame,
  RefreshCw,
  Search,
} from 'lucide-react';
import type {
  CaptureSummary,
  CatalogTagEntry,
  MangaSearchResult,
  SearchSourceStatus,
  SeriesGroup,
} from '../types/scanflow';
import {
  API_BASE,
  browseCatalog,
  fetchCatalogTags,
  fetchDiscoverSources,
  searchMangaOnline,
  setCatalogTag,
} from '../services/api';
import { CoverImage } from './CoverImage';
import {
  SeriesChaptersModal,
  TAG_OPTIONS,
  getTagKey,
  type TagFilterId,
} from './SeriesChaptersModal';
import { DiscoverSpace } from './DiscoverSpace';
import { SitesHealthPanel } from './SitesHealthPanel';
import { TaggedSpace } from './TaggedSpace';

interface BrowseSpaceProps {
  onImportedChapter: (capture: CaptureSummary, openNow: boolean, autoTranslate?: boolean) => Promise<void>;
  onNotify: (title: string, message: string, tone?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
  initialTab?: 'explore' | 'tagged' | 'discover' | 'health';
  onTabChange?: (tab: 'explore' | 'tagged' | 'discover') => void;
  libraryGroups?: SeriesGroup[];
  onOpenLibrarySeries?: (seriesId: string) => void;
}

const GENRES = [
  { id: 'all', label: 'Tous' },
  { id: 'action', label: 'Action' },
  { id: 'romance', label: 'Romance' },
  { id: 'fantasy', label: 'Fantasy' },
  { id: 'drama', label: 'Drama' },
  { id: 'thriller', label: 'Thriller' },
  { id: 'comedy', label: 'Comedy' },
  { id: '18+', label: '18+ / Adult' },
];

const DEFAULT_SITES = [
  { id: 'webtoons_en', label: 'Webtoons EN' },
  { id: 'webtoons_zh', label: 'Webtoons ZH' },
  { id: 'naver_kr', label: 'Naver KR' },
];

const isAdultSite = (idOrLabel: string) => /hentai|18\+|nsfw|manhwa18|adult/i.test(idOrLabel);

const MAX_CACHE_ENTRIES = 20;

export function BrowseSpace({
  onImportedChapter,
  onNotify,
  onLog,
  initialTab = 'explore',
  onTabChange,
  libraryGroups = [],
  onOpenLibrarySeries,
}: BrowseSpaceProps) {
  const [activeSubTab, setActiveSubTab] = useState<'explore' | 'tagged' | 'discover' | 'health'>(initialTab);
  const [siteOptions, setSiteOptions] = useState(DEFAULT_SITES);
  const [siteStates, setSiteStates] = useState<Record<string, 'neutral' | 'include' | 'exclude'>>({});
  const [genre, setGenre] = useState('all');
  const [sort, setSort] = useState<'popular' | 'latest'>('popular');
  const [page, setPage] = useState(1);
  const [loading, setLoading] = useState(true);
  const [searchQuery, setSearchQuery] = useState('');
  const [tagFilter, setTagFilter] = useState<TagFilterId>('all');
  const [catalogTags, setCatalogTags] = useState<Record<string, CatalogTagEntry>>({});
  const [allResults, setAllResults] = useState<MangaSearchResult[]>([]);
  const [searchSourceStatus, setSearchSourceStatus] = useState<Record<string, SearchSourceStatus> | null>(null);
  const [sourcesReady, setSourcesReady] = useState(false);
  const cacheRef = useRef<Map<string, MangaSearchResult[]>>(new Map());
  const catalogReqIdRef = useRef(0);
  const mountedRef = useRef(true);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
    };
  }, []);

  useEffect(() => {
    setActiveSubTab(initialTab);
  }, [initialTab]);

  const switchSubTab = (tab: 'explore' | 'tagged' | 'discover' | 'health') => {
    setActiveSubTab(tab);
    if (tab === 'explore' || tab === 'tagged' || tab === 'discover') {
      onTabChange?.(tab);
    }
  };

  const taggedVisibleCount = useMemo(
    () => Object.values(catalogTags).filter((e) => e?.tag && e.tag !== 'hidden').length,
    [catalogTags]
  );

  // Chapter modal state
  const [activeSeries, setActiveSeries] = useState<MangaSearchResult | null>(null);

  useEffect(() => {
    let alive = true;
    fetchCatalogTags().then((tags) => {
      if (alive) setCatalogTags(tags);
    });
    fetchDiscoverSources()
      .then((d) => {
        if (!alive) return;
        if (d.custom && d.custom.length > 0) {
          const merged = [...DEFAULT_SITES];
          for (const c of d.custom) {
            if (!merged.some((m) => m.id === c.id)) {
              merged.push({ id: c.id, label: c.label || c.host });
            }
          }
          setSiteOptions(merged);
          // +18 sites start in 'exclude' (orange) by default until clicked
          setSiteStates((prev) => {
            const next = { ...prev };
            for (const c of d.custom) {
              if (isAdultSite(c.id) || isAdultSite(c.label || c.host)) {
                if (!(c.id in next)) next[c.id] = 'exclude';
              }
            }
            return next;
          });
        }
      })
      .finally(() => {
        if (alive) setSourcesReady(true);
      });
    return () => {
      alive = false;
    };
  }, []);

  const includedSites = useMemo(
    () => siteOptions.filter((s) => siteStates[s.id] === 'include').map((s) => s.id),
    [siteOptions, siteStates]
  );
  const excludedSites = useMemo(
    () => new Set(siteOptions.filter((s) => siteStates[s.id] === 'exclude').map((s) => s.id)),
    [siteOptions, siteStates]
  );

  const loadCatalog = useCallback(async (forceRefresh = false) => {
    const reqId = ++catalogReqIdRef.current;
    const activeFetchSites =
      includedSites.length > 0
        ? includedSites
        : siteOptions.filter((s) => !excludedSites.has(s.id)).map((s) => s.id);
    const sitesParam = activeFetchSites.length > 0 ? activeFetchSites : ['all'];
    const cacheKey = `${sitesParam.join(',')}:${genre}:${sort}:${page}`;
    if (!forceRefresh && cacheRef.current.has(cacheKey)) {
      const cached = cacheRef.current.get(cacheKey)!;
      // Refresh LRU order
      cacheRef.current.delete(cacheKey);
      cacheRef.current.set(cacheKey, cached);
      setAllResults(cached);
      setLoading(false);
      return;
    }
    setLoading(true);
    try {
      const res = await browseCatalog({
        sites: sitesParam,
        genre,
        sort,
        page,
      });
      if (!mountedRef.current || reqId !== catalogReqIdRef.current) return;
      const items = res.results || [];
      cacheRef.current.delete(cacheKey);
      cacheRef.current.set(cacheKey, items);
      while (cacheRef.current.size > MAX_CACHE_ENTRIES) {
        const oldestKey = cacheRef.current.keys().next().value;
        if (oldestKey === undefined) break;
        cacheRef.current.delete(oldestKey);
      }
      setAllResults(items);
      onLog('Browse', `Loaded ${items.length} series (genre=${genre}, sort=${sort}, page=${page}).`, 'info');
    } catch (err) {
      if (!mountedRef.current || reqId !== catalogReqIdRef.current) return;
      onNotify('Browse failed', err instanceof Error ? err.message : 'Unable to load catalog', 'error');
    } finally {
      if (mountedRef.current && reqId === catalogReqIdRef.current) {
        setLoading(false);
      }
    }
  }, [excludedSites, genre, includedSites, onLog, onNotify, page, siteOptions, sort]);

  useEffect(() => {
    if (!sourcesReady) return;
    loadCatalog(false);
  }, [sourcesReady, loadCatalog]);

  // 3-state local filter + tag filter: hide 'hidden' items by default unless tagFilter === 'hidden'
  const results = useMemo(() => {
    let list = allResults.filter((item) => {
      if (includedSites.length > 0 && !includedSites.includes(item.source)) return false;
      if (includedSites.length === 0 && excludedSites.has(item.source)) return false;
      if (
        includedSites.length === 0 &&
        genre !== '18+' &&
        isAdultSite(item.source || '') &&
        siteStates[item.source] !== 'neutral'
      ) {
        return false;
      }
      const t = catalogTags[getTagKey(item)]?.tag || '';
      if (tagFilter === 'all' && t === 'hidden') return false;
      if (tagFilter !== 'all' && t !== tagFilter) return false;
      return true;
    });
    const q = searchQuery.trim().toLowerCase();
    if (q) {
      list = list.filter((item) => item.title.toLowerCase().includes(q));
    }
    return list;
  }, [allResults, catalogTags, excludedSites, genre, includedSites, searchQuery, siteStates, tagFilter]);

  const handleSetTag = async (item: MangaSearchResult, tag: string) => {
    const key = getTagKey(item);
    try {
      const updated = await setCatalogTag(key, tag, item.title, item.url, {
        cover: item.cover,
        source: item.source,
        author: item.author,
        lang: item.lang,
        chapters_count: item.chapters_count,
        latest_chapter: (item as { latest_chapter?: string }).latest_chapter,
      });
      setCatalogTags(updated);
    } catch (err) {
      onNotify('Tag error', err instanceof Error ? err.message : 'Unable to save tag', 'error');
    }
  };

  // Cycle: neutral -> include (green) -> exclude (orange) -> neutral
  const cycleSiteState = (id: string) => {
    setPage(1);
    setSiteStates((prev) => {
      const cur = prev[id] || 'neutral';
      const next: 'neutral' | 'include' | 'exclude' =
        cur === 'neutral' ? 'include' : cur === 'include' ? 'exclude' : 'neutral';
      return { ...prev, [id]: next };
    });
  };

  const handleOnlineSearch = async (e?: React.FormEvent) => {
    if (e) e.preventDefault();
    const q = searchQuery.trim();
    if (!q) {
      loadCatalog(false);
      return;
    }
    const reqId = ++catalogReqIdRef.current;
    setLoading(true);
    try {
      const targetSite = includedSites.length === 1 ? includedSites[0] : 'all';
      const res = await searchMangaOnline(q, targetSite);
      if (!mountedRef.current || reqId !== catalogReqIdRef.current) return;
      setAllResults(res.results || []);
      setSearchSourceStatus(res.source_status || null);
      onLog('Browse Search', `"${q}" -> ${(res.results || []).length} résultats.`, 'info');
    } catch (err) {
      if (!mountedRef.current || reqId !== catalogReqIdRef.current) return;
      onNotify('Search failed', err instanceof Error ? err.message : 'Unable to search', 'error');
    } finally {
      if (mountedRef.current && reqId === catalogReqIdRef.current) {
        setLoading(false);
      }
    }
  };

  const openSeriesChapters = (series: MangaSearchResult) => {
    setActiveSeries(series);
  };

  return (
    <div className="space-y-5">
      {/* Header + Unified Explore / Mes Tags Tab Bar */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
        <div className="space-y-2">
          <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white flex items-center gap-2">
            {activeSubTab === 'tagged' ? (
              <Bookmark className="h-5 w-5 text-indigo-500" aria-hidden="true" />
            ) : activeSubTab === 'discover' ? (
              <Compass className="h-5 w-5 text-indigo-500" aria-hidden="true" />
            ) : (
              <Flame className="h-5 w-5 text-indigo-500" aria-hidden="true" />
            )}
            <span>
              {activeSubTab === 'tagged'
                ? 'Mes Manhwas Taggués'
                : activeSubTab === 'discover'
                  ? 'Discover & Extract'
                  : 'Catalogue Multi-Sites'}
            </span>
          </h1>
          <div
            role="tablist"
            aria-label="Catalogue ou Manhwas taggués"
            className="inline-flex max-w-full overflow-x-auto p-1 rounded-xl bg-slate-200/75 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a]"
          >
            <button
              type="button"
              role="tab"
              aria-selected={activeSubTab === 'explore'}
              onClick={() => switchSubTab('explore')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                activeSubTab === 'explore'
                  ? 'bg-white dark:bg-[#1f263b] text-slate-900 dark:text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <Flame className="h-3.5 w-3.5 text-amber-500" />
              <span>Explorer Multi-Sites</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeSubTab === 'tagged'}
              onClick={() => switchSubTab('tagged')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                activeSubTab === 'tagged'
                  ? 'bg-indigo-600 text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <Bookmark className="h-3.5 w-3.5" />
              <span>Mes Tags</span>
              <span
                className={`px-1.5 py-0.2 rounded-full text-[10px] font-mono-tabular ${
                  activeSubTab === 'tagged'
                    ? 'bg-white/20 text-white'
                    : 'bg-indigo-500/15 text-indigo-600 dark:text-indigo-400'
                }`}
              >
                {taggedVisibleCount}
              </span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeSubTab === 'discover'}
              onClick={() => switchSubTab('discover')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                activeSubTab === 'discover'
                  ? 'bg-indigo-600 text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <Compass className="h-3.5 w-3.5" />
              <span>Discover &amp; Extract</span>
            </button>
            <button
              type="button"
              role="tab"
              aria-selected={activeSubTab === 'health'}
              onClick={() => switchSubTab('health')}
              className={`inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg text-xs font-semibold transition-colors ${
                activeSubTab === 'health'
                  ? 'bg-emerald-600 text-white shadow-xs'
                  : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
              }`}
            >
              <Activity className="h-3.5 w-3.5" />
              <span>Sites Health</span>
            </button>
          </div>
        </div>

        {activeSubTab === 'explore' && (
          <div className="flex items-center gap-2 self-start lg:self-auto">
            <div className="inline-flex p-1 rounded-lg bg-slate-200/70 dark:bg-[#131722] border border-slate-200 dark:border-[#23293a]">
              {(['popular', 'latest'] as const).map((s) => (
                <button
                  key={s}
                  type="button"
                  onClick={() => {
                    setPage(1);
                    setSort(s);
                  }}
                  className={`px-3 py-1.5 text-xs font-semibold rounded-md transition-colors capitalize ${
                    sort === s
                      ? 'bg-white dark:bg-[#1e2436] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-600 dark:text-slate-400'
                  }`}
                >
                  {s === 'popular' ? 'Populaire' : 'Récents'}
                </button>
              ))}
            </div>

            <button
              type="button"
              onClick={() => loadCatalog(true)}
              disabled={loading}
              className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span>Actualiser</span>
            </button>
          </div>
        )}
      </div>

      {activeSubTab === 'health' ? (
        <SitesHealthPanel onNotify={onNotify} />
      ) : activeSubTab === 'tagged' ? (
        <TaggedSpace
          embedded
          onImportedChapter={onImportedChapter}
          onNotify={onNotify}
          onGoToBrowse={() => switchSubTab('explore')}
          libraryGroups={libraryGroups}
          onOpenLibrarySeries={onOpenLibrarySeries}
          onTagsUpdated={setCatalogTags}
        />
      ) : activeSubTab === 'discover' ? (
        <DiscoverSpace
          embedded
          onImportedChapter={(capture, openNow) => {
            void onImportedChapter(capture, openNow, false);
          }}
          onNotify={onNotify}
          onLog={onLog}
        />
      ) : (
        <>

      {/* Search Bar + Site & Genre Filters */}
      <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4 space-y-3">
        <form onSubmit={handleOnlineSearch} className="flex gap-2">
          <div className="relative flex-1">
            <Search className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Rechercher une manhwa dans tous les sites (Lookism, Eleceed, Superfish...)..."
              className="w-full pl-9 pr-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            />
          </div>
          <button
            type="submit"
            disabled={loading}
            className="px-4 py-2 text-xs font-semibold rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50 transition-colors whitespace-nowrap"
          >
            Rechercher
          </button>
          {searchQuery && (
            <button
              type="button"
              onClick={() => {
                setSearchQuery('');
                setSearchSourceStatus(null);
                loadCatalog(false);
              }}
              className="px-3 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] text-slate-500 hover:text-slate-900 dark:hover:text-white"
            >
              Reset
            </button>
          )}
        </form>

        {searchSourceStatus && Object.keys(searchSourceStatus).length > 0 && (
          <div className="flex flex-wrap items-center gap-1.5 text-[11px]">
            <span className="font-semibold text-slate-400 mr-1">Sources:</span>
            {Object.values(searchSourceStatus).map((st) => {
              const badgeCls =
                st.status === 'ok'
                  ? 'bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 border-emerald-500/30'
                  : st.status === 'cf'
                    ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400 border-amber-500/30'
                    : 'bg-rose-500/15 text-rose-600 dark:text-rose-400 border-rose-500/30';
              const tag = st.status === 'ok' ? `${st.count}` : st.status === 'cf' ? 'CF' : 'Err';
              return (
                <span
                  key={st.id}
                  title={`${st.label}: ${st.reason || st.status} (${st.latency_ms}ms)`}
                  className={`inline-flex items-center gap-1 px-2 py-0.5 rounded-md border font-medium ${badgeCls}`}
                >
                  <span>{st.label}</span>
                  <span className="font-mono-tabular font-bold">{tag}</span>
                </span>
              );
            })}
          </div>
        )}

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400 mr-1">Sites:</span>
          <button
            type="button"
            onClick={() => {
              setPage(1);
              setSiteStates(() => {
                const reset: Record<string, 'neutral' | 'include' | 'exclude'> = {};
                for (const s of siteOptions) {
                  if (isAdultSite(s.id) || isAdultSite(s.label)) reset[s.id] = 'exclude';
                }
                return reset;
              });
            }}
            className={`px-2.5 py-1 rounded-lg text-xs font-semibold border transition-colors ${
              includedSites.length === 0 && excludedSites.size === 0
                ? 'bg-indigo-600 border-indigo-600 text-white'
                : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300'
            }`}
          >
            Tous les sites
          </button>
          {siteOptions.map((s) => {
            const st = siteStates[s.id] || 'neutral';
            return (
              <button
                key={s.id}
                type="button"
                onClick={() => cycleSiteState(s.id)}
                title="Clic 1: Vert (Uniquement ce site) • Clic 2: Orange (Exclure ce site) • Clic 3: Normal"
                className={`px-2.5 py-1 rounded-lg text-xs font-semibold border transition-colors ${
                  st === 'include'
                    ? 'bg-emerald-600 border-emerald-600 text-white shadow-sm shadow-emerald-600/25'
                    : st === 'exclude'
                      ? 'bg-orange-500 border-orange-500 text-white shadow-sm shadow-orange-500/25'
                      : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
                }`}
              >
                {s.label}
              </button>
            );
          })}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400 mr-1">Genre:</span>
          {GENRES.map((g) => (
            <button
              key={g.id}
              type="button"
              onClick={() => {
                setPage(1);
                setGenre(g.id);
              }}
              className={`px-2.5 py-1 rounded-lg text-xs font-semibold border transition-colors ${
                genre === g.id
                  ? 'bg-emerald-600 border-emerald-600 text-white'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
              }`}
            >
              {g.label}
            </button>
          ))}
        </div>

        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400 mr-1">Filtre Page:</span>
            {[
              { id: 'all' as const, label: 'Tous' },
              ...TAG_OPTIONS.map((t) => ({ id: t.id, label: t.label })),
            ].map((t) => (
              <button
                key={t.id}
                type="button"
                onClick={() => setTagFilter(t.id)}
                className={`px-2.5 py-1 rounded-lg text-xs font-semibold border transition-colors ${
                  tagFilter === t.id
                    ? 'bg-sky-600 border-sky-600 text-white'
                    : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
                }`}
              >
                {t.label}
              </button>
            ))}
          </div>
          {taggedVisibleCount > 0 && (
            <button
              type="button"
              onClick={() => switchSubTab('tagged')}
              className="text-xs font-semibold text-indigo-600 dark:text-indigo-400 hover:underline whitespace-nowrap"
            >
              Ouvrir toute ma liste tagguée ({taggedVisibleCount}) →
            </button>
          )}
        </div>
      </div>

      {/* Poster Grid */}
      {loading ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
          {Array.from({ length: 12 }).map((_, i) => (
            <div key={i} className="aspect-[3/4] rounded-xl bg-slate-200 dark:bg-[#1a2030] animate-pulse" />
          ))}
        </div>
      ) : results.length === 0 ? (
        <div className="text-center py-16 text-sm text-slate-500">
          Aucun résultat pour ces filtres. Essayez un autre genre ou site.
        </div>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
          {results.map((item) => {
            const coverSrc = item.cover
              ? item.cover.includes('/proxy-img')
                ? item.cover
                : `${API_BASE}/proxy-img?url=${encodeURIComponent(item.cover)}&referer=${encodeURIComponent(item.url)}`
              : '';
            const curTag = catalogTags[getTagKey(item)]?.tag || '';
            const tagMeta = TAG_OPTIONS.find((t) => t.id === curTag);
            return (
              <div
                key={`${item.source}:${item.url}`}
                onClick={() => openSeriesChapters(item)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') openSeriesChapters(item); }}
                className="group cursor-pointer text-left rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden hover:border-indigo-500/60 transition-all flex flex-col"
              >
                <div className="relative aspect-[3/4] bg-slate-900 overflow-hidden">
                  <CoverImage
                    src={coverSrc}
                    alt={item.title}
                    fallbackTitle={item.title}
                    className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                  />
                  <span className="absolute top-2 left-2 px-1.5 py-0.5 rounded text-[10px] font-bold bg-black/70 text-white backdrop-blur-xs">
                    {item.author || item.source}
                  </span>
                  {tagMeta && (
                    <span className={`absolute top-2 right-2 px-1.5 py-0.5 rounded text-[10px] font-bold shadow-xs ${tagMeta.badgeClass}`}>
                      {tagMeta.label}
                    </span>
                  )}
                  {(item.chapters_count || (item as { latest_chapter?: string }).latest_chapter) && (
                    <div className="absolute bottom-2 left-2 right-2 flex items-center justify-between text-[11px] font-mono-tabular text-white">
                      <span className="px-1.5 py-0.5 rounded bg-black/65 backdrop-blur-xs">
                        {item.chapters_count ? `${item.chapters_count} ch` : ''}
                      </span>
                      {(item as { latest_chapter?: string }).latest_chapter && (
                        <span className="px-1.5 py-0.5 rounded bg-emerald-600/90 text-white text-[10px] font-semibold">
                          {(item as { latest_chapter?: string }).latest_chapter}
                        </span>
                      )}
                    </div>
                  )}
                </div>
                <div className="p-2.5 flex-1 flex flex-col justify-between gap-2">
                  <h3 className="text-xs font-semibold text-slate-900 dark:text-white line-clamp-2 leading-snug">
                    {item.title}
                  </h3>
                  <select
                    aria-label={`Tag pour ${item.title}`}
                    value={curTag}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      e.stopPropagation();
                      handleSetTag(item, e.target.value);
                    }}
                    className="w-full px-2 py-1 text-[11px] font-medium rounded-md border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-700 dark:text-slate-300"
                  >
                    <option value="">+ Tag (Statut)</option>
                    {TAG_OPTIONS.map((t) => (
                      <option key={t.id} value={t.id}>
                        {t.label}
                      </option>
                    ))}
                  </select>
                </div>
              </div>
            );
          })}
        </div>
      )}

      {/* Pagination */}
      <div className="flex items-center justify-center gap-3 pt-2">
        <button
          type="button"
          disabled={page <= 1 || loading}
          onClick={() => setPage((p) => Math.max(1, p - 1))}
          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] disabled:opacity-40"
        >
          <ChevronLeft className="h-3.5 w-3.5" />
          <span>Précédent</span>
        </button>
        <span className="text-xs font-mono-tabular text-slate-500">Page {page}</span>
        <button
          type="button"
          disabled={loading}
          onClick={() => setPage((p) => p + 1)}
          className="inline-flex items-center gap-1 px-3 py-1.5 rounded-lg text-xs font-semibold border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] disabled:opacity-40"
        >
          <span>Suivant</span>
          <ChevronRight className="h-3.5 w-3.5" />
        </button>
      </div>
      </>
      )}

      <SeriesChaptersModal
        series={activeSeries}
        libraryGroups={libraryGroups}
        onClose={() => setActiveSeries(null)}
        onImportedChapter={onImportedChapter}
        onNotify={onNotify}
      />
    </div>
  );
}
