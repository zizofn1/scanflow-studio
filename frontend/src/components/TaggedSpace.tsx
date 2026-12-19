import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Bookmark, BookOpen, ExternalLink, RefreshCw, Search, Sparkles } from 'lucide-react';
import type {
  CaptureSummary,
  CatalogTagEntry,
  MangaSearchResult,
  SeriesGroup,
} from '../types/scanflow';
import { normalizeLangCode } from '../utils/lang';
import {
  API_BASE,
  fetchCatalogTags,
  refreshCatalogTagsMetadata,
  setCatalogTag,
} from '../services/api';
import { CoverImage } from './CoverImage';
import {
  SeriesChaptersModal,
  TAG_OPTIONS,
  type TagFilterId,
} from './SeriesChaptersModal';

interface TaggedSpaceProps {
  onImportedChapter: (capture: CaptureSummary, openNow: boolean, autoTranslate?: boolean) => Promise<void>;
  onNotify: (title: string, message: string, tone?: 'info' | 'success' | 'warning' | 'error') => void;
  onGoToBrowse: () => void;
  libraryGroups?: SeriesGroup[];
  onOpenLibrarySeries?: (seriesId: string) => void;
  embedded?: boolean;
  onTagsUpdated?: (tags: Record<string, CatalogTagEntry>) => void;
}

interface TaggedItem {
  key: string;
  entry: CatalogTagEntry;
  series: MangaSearchResult;
  localGroup?: SeriesGroup;
}

/** Workspace tab displaying all manhwas that the user has tagged, with auto-cover & update checks. */
export function TaggedSpace({
  onImportedChapter,
  onNotify,
  onGoToBrowse,
  libraryGroups = [],
  onOpenLibrarySeries,
  embedded = false,
  onTagsUpdated,
}: TaggedSpaceProps) {
  const [catalogTags, setCatalogTags] = useState<Record<string, CatalogTagEntry>>({});
  const [loading, setLoading] = useState(true);
  const [enriching, setEnriching] = useState(false);
  const [tagFilter, setTagFilter] = useState<TagFilterId>('all');
  const [searchQuery, setSearchQuery] = useState('');
  const [activeSeries, setActiveSeries] = useState<MangaSearchResult | null>(null);
  const autoEnrichedRef = useRef(false);

  const loadTags = useCallback(async () => {
    setLoading(true);
    try {
      const tags = await fetchCatalogTags();
      setCatalogTags(tags);
      onTagsUpdated?.(tags);
      // Auto-fetch missing covers / latest chapters once per mount
      if (!autoEnrichedRef.current) {
        const needsCover = Object.values(tags).some(
          (e) => e && e.tag && e.tag !== 'hidden' && (!e.cover || !e.latest_chapter)
        );
        if (needsCover) {
          autoEnrichedRef.current = true;
          setEnriching(true);
          refreshCatalogTagsMetadata()
            .then((res) => {
              if (res.tags && Object.keys(res.tags).length > 0) {
                setCatalogTags(res.tags);
                onTagsUpdated?.(res.tags);
              }
            })
            .catch(() => {})
            .finally(() => setEnriching(false));
        }
      }
    } finally {
      setLoading(false);
    }
  }, [onTagsUpdated]);

  useEffect(() => {
    loadTags();
  }, [loadTags]);

  const handleEnrichOnline = async () => {
    setEnriching(true);
    try {
      const res = await refreshCatalogTagsMetadata();
      setCatalogTags(res.tags);
      onTagsUpdated?.(res.tags);
      onNotify(
        'Liste tagguée mise à jour',
        res.updated > 0
          ? `${res.updated} manhwa(s) enrichi(s) avec cover & dernier chapitre.`
          : 'Tous les covers et chapitres sont déjà à jour.',
        'success'
      );
    } catch (err) {
      onNotify('Erreur mise à jour', err instanceof Error ? err.message : 'Impossible de vérifier en ligne', 'error');
    } finally {
      setEnriching(false);
    }
  };

  const allItems = useMemo<TaggedItem[]>(() => {
    const normTitle = (s: string) => s.toLowerCase().replace(/[^a-z0-9\u0600-\u06ff]+/g, '');
    const libByTitle = new Map<string, SeriesGroup>();
    for (const g of libraryGroups) {
      libByTitle.set(normTitle(g.name), g);
    }

    return Object.entries(catalogTags)
      .filter(([, entry]) => Boolean(entry?.tag))
      .map(([key, entry]) => {
        const url = entry.url || key;
        const title = entry.title || url;
        let source = entry.source || '';
        if (!source && url.startsWith('http')) {
          try {
            source = new URL(url).hostname.replace(/^www\./, '');
          } catch {
            source = 'catalog';
          }
        }
        const localGroup = libByTitle.get(normTitle(title));
        const series: MangaSearchResult = {
          title,
          url,
          cover: entry.cover || '',
          source: (source || 'webtoons_en') as MangaSearchResult['source'],
          source_label: source || 'catalog',
          lang: normalizeLangCode(entry.lang, 'EN'),
          author: entry.author,
          chapters_count: entry.chapters_count,
          latest_chapter: entry.latest_chapter,
        };
        return { key, entry, series, localGroup };
      })
      .sort((a, b) => (b.entry.updated_at || '').localeCompare(a.entry.updated_at || ''));
  }, [catalogTags, libraryGroups]);

  const countsByTag = useMemo(() => {
    const counts: Record<string, number> = { all: 0, plan: 0, reading: 0, completed: 0, hidden: 0 };
    for (const item of allItems) {
      const t = item.entry.tag;
      if (t in counts) counts[t] += 1;
      if (t !== 'hidden') counts.all += 1;
    }
    return counts;
  }, [allItems]);

  const filteredItems = useMemo(() => {
    const q = searchQuery.trim().toLowerCase();
    return allItems.filter(({ entry, series }) => {
      if (tagFilter === 'all' && entry.tag === 'hidden') return false;
      if (tagFilter !== 'all' && entry.tag !== tagFilter) return false;
      if (q) {
        const hay = `${series.title} ${series.author || ''} ${series.source || ''}`.toLowerCase();
        if (!hay.includes(q)) return false;
      }
      return true;
    });
  }, [allItems, searchQuery, tagFilter]);

  const handleChangeTag = async (item: TaggedItem, newTag: string) => {
    try {
      const updated = await setCatalogTag(
        item.key,
        newTag,
        item.series.title,
        item.series.url,
        {
          cover: item.entry.cover,
          source: item.entry.source,
          author: item.entry.author,
          lang: item.entry.lang,
          chapters_count: item.entry.chapters_count,
          latest_chapter: item.entry.latest_chapter,
        }
      );
      setCatalogTags(updated);
      onTagsUpdated?.(updated);
    } catch (err) {
      onNotify('Tag error', err instanceof Error ? err.message : 'Unable to save tag', 'error');
    }
  };

  return (
    <div className="space-y-5">
      {/* Header (shown standalone or compact when embedded) */}
      {!embedded ? (
        <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
          <div>
            <h1 className="text-xl sm:text-2xl font-bold tracking-tight text-slate-900 dark:text-white flex items-center gap-2">
              <Bookmark className="h-5 w-5 text-indigo-500" aria-hidden="true" />
              <span>Ma Liste Tagguée</span>
              <span className="px-2 py-0.5 rounded-full text-xs font-mono-tabular bg-indigo-500/15 text-indigo-500">
                {countsByTag.all}
              </span>
            </h1>
            <p className="text-xs sm:text-sm text-slate-500 dark:text-slate-400 mt-0.5">
              Vos manhwas suivis (À lire, En cours, Terminé, Masqué) avec vérification automatique des covers et derniers chapitres.
            </p>
          </div>

          <div className="flex items-center gap-2 self-start sm:self-auto">
            <button
              type="button"
              onClick={handleEnrichOnline}
              disabled={enriching || loading}
              className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-lg border border-indigo-500/30 bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 disabled:opacity-50"
            >
              <Sparkles className={`h-3.5 w-3.5 ${enriching ? 'animate-pulse' : ''}`} />
              <span>{enriching ? 'Vérification...' : 'Covers & Nouveautés'}</span>
            </button>
            <button
              type="button"
              onClick={loadTags}
              disabled={loading}
              className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-slate-700 dark:text-slate-200 hover:bg-slate-50 dark:hover:bg-[#1a2030] disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
              <span>Actualiser</span>
            </button>
          </div>
        </div>
      ) : null}

      {/* Filter & Quick-Sync Bar */}
      <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-4 space-y-3">
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative flex-1 min-w-[200px]">
            <Search className="h-4 w-4 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2 pointer-events-none" />
            <input
              type="search"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Filtrer dans vos manhwas taggués..."
              className="w-full pl-9 pr-3 py-2 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-900 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
            />
          </div>
          {embedded && (
            <button
              type="button"
              onClick={handleEnrichOnline}
              disabled={enriching || loading}
              className="inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-lg border border-indigo-500/30 bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 disabled:opacity-50 whitespace-nowrap"
            >
              <Sparkles className={`h-3.5 w-3.5 ${enriching ? 'animate-pulse' : ''}`} />
              <span>{enriching ? 'Sync en cours...' : 'Sync Covers & Nouveautés'}</span>
            </button>
          )}
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <span className="text-[11px] font-bold uppercase tracking-wider text-slate-400 mr-1">
            Statut:
          </span>
          {[
            { id: 'all' as const, label: 'Tous' },
            ...TAG_OPTIONS.map((t) => ({ id: t.id, label: t.label })),
          ].map((t) => (
            <button
              key={t.id}
              type="button"
              onClick={() => setTagFilter(t.id)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg text-xs font-semibold border transition-colors ${
                tagFilter === t.id
                  ? 'bg-indigo-600 border-indigo-600 text-white'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
              }`}
            >
              <span>{t.label}</span>
              <span
                className={`px-1.5 py-0.2 rounded text-[10px] font-mono-tabular ${
                  tagFilter === t.id
                    ? 'bg-white/20 text-white'
                    : 'bg-slate-100 dark:bg-[#1e2436] text-slate-500 dark:text-slate-400'
                }`}
              >
                {countsByTag[t.id] ?? 0}
              </span>
            </button>
          ))}
        </div>
      </div>

      {/* Poster Grid */}
      {loading ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="aspect-[3/4] rounded-xl bg-slate-200 dark:bg-[#1a2030] animate-pulse" />
          ))}
        </div>
      ) : filteredItems.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-300 dark:border-[#2a3147] p-12 text-center space-y-3">
          <Bookmark className="h-8 w-8 text-slate-400 mx-auto" />
          <div className="text-sm font-semibold text-slate-700 dark:text-slate-200">
            {allItems.length === 0
              ? 'Aucun manhwa taggué pour le moment.'
              : 'Aucun manhwa dans cette catégorie.'}
          </div>
          <p className="text-xs text-slate-500 max-w-md mx-auto">
            Assignez un tag (À lire, En cours, Terminé…) sur n&apos;importe quelle série du catalogue pour la suivre ici.
          </p>
          <button
            type="button"
            onClick={onGoToBrowse}
            className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition-colors"
          >
            <span>Explorer le catalogue</span>
          </button>
        </div>
      ) : (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4">
          {filteredItems.map((item) => {
            const { series, entry, localGroup } = item;
            const rawCover = series.cover || localGroup?.coverUrl || '';
            const coverSrc = rawCover
              ? rawCover.startsWith('http') && !rawCover.includes('/proxy-img') && !rawCover.includes('127.0.0.1')
                ? `${API_BASE}/proxy-img?url=${encodeURIComponent(rawCover)}&referer=${encodeURIComponent(series.url)}`
                : rawCover
              : '';
            const tagMeta = TAG_OPTIONS.find((t) => t.id === entry.tag);
            return (
              <div
                key={item.key}
                onClick={() => setActiveSeries(series)}
                role="button"
                tabIndex={0}
                onKeyDown={(e) => {
                  if (e.key === 'Enter' || e.key === ' ') setActiveSeries(series);
                }}
                className="group cursor-pointer text-left rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden hover:border-indigo-500/60 transition-all flex flex-col"
              >
                <div className="relative aspect-[3/4] bg-slate-900 overflow-hidden">
                  <CoverImage
                    src={coverSrc}
                    alt={series.title}
                    fallbackTitle={series.title}
                    className="w-full h-full object-cover group-hover:scale-105 transition-transform duration-300"
                  />
                  <span className="absolute top-2 left-2 px-1.5 py-0.5 rounded text-[10px] font-bold bg-black/70 text-white backdrop-blur-xs max-w-[52%] truncate">
                    {series.author || series.source}
                  </span>
                  {tagMeta && (
                    <span className={`absolute top-2 right-2 px-1.5 py-0.5 rounded text-[10px] font-bold shadow-xs ${tagMeta.badgeClass}`}>
                      {tagMeta.label}
                    </span>
                  )}
                  <div className="absolute bottom-2 left-2 right-2 flex items-center justify-between gap-1 text-[11px] font-mono-tabular text-white">
                    {localGroup && onOpenLibrarySeries ? (
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          onOpenLibrarySeries(localGroup.id);
                        }}
                        title="Déjà téléchargé — ouvrir dans Ma Bibliothèque"
                        className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-indigo-600/95 hover:bg-indigo-500 text-white text-[10px] font-semibold shadow-xs"
                      >
                        <BookOpen className="h-2.5 w-2.5" />
                        <span>Biblio ({localGroup.totalChapters})</span>
                      </button>
                    ) : series.chapters_count ? (
                      <span className="px-1.5 py-0.5 rounded bg-black/65 backdrop-blur-xs">
                        {series.chapters_count} ch
                      </span>
                    ) : (
                      <span />
                    )}
                    {series.latest_chapter && (
                      <span className="px-1.5 py-0.5 rounded bg-emerald-600/90 text-white text-[10px] font-semibold truncate max-w-[55%]">
                        {series.latest_chapter}
                      </span>
                    )}
                  </div>
                </div>
                <div className="p-2.5 flex-1 flex flex-col justify-between gap-2">
                  <div className="flex items-start justify-between gap-1">
                    <h3 className="text-xs font-semibold text-slate-900 dark:text-white line-clamp-2 leading-snug">
                      {series.title}
                    </h3>
                    {series.url.startsWith('http') && (
                      <a
                        href={series.url}
                        target="_blank"
                        rel="noreferrer"
                        onClick={(e) => e.stopPropagation()}
                        title="Ouvrir le site source"
                        className="p-1 rounded text-slate-400 hover:text-indigo-500 shrink-0"
                      >
                        <ExternalLink className="h-3 w-3" />
                      </a>
                    )}
                  </div>
                  <select
                    aria-label={`Tag pour ${series.title}`}
                    value={entry.tag}
                    onClick={(e) => e.stopPropagation()}
                    onChange={(e) => {
                      e.stopPropagation();
                      handleChangeTag(item, e.target.value);
                    }}
                    className="w-full px-2 py-1 text-[11px] font-medium rounded-md border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-700 dark:text-slate-300"
                  >
                    <option value="">Retirer le tag</option>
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
