import { useEffect, useMemo, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  Check,
  Cloud,
  CloudUpload,
  Database,
  Download,
  Eye,
  EyeOff,
  Globe,
  Heart,
  ImagePlus,
  Loader2,
  Lock,
  Play,
  RefreshCw,
  Search,
  Sparkles,
  Trash2,
  X,
  Layers,
  Zap,
} from 'lucide-react';
import type { CaptureSummary, LangCode, MangaChaptersResponse, SeriesGroup, StudioViewMode } from '../types/scanflow';
import {
  filterSeriesGroups,
  formatChapterLabel,
  groupCapturesBySeries,
  parseChapterNumber,
  type DatasetFilterMode,
} from '../utils/grouping';
import { CoverImage } from './CoverImage';
import {
  API_BASE,
  authorizeGDrive,
  checkSeriesUpdates,
  extractChapterUrl,
  fetchGDriveStatus,
  fetchRemoteSeriesChapters,
  fetchSeriesCover,
  startPipelineJob,
  syncCaptureToDrive,
  importChapterToWorkspace,
  lockAllCaptures,
} from '../services/api';

const SERIES_TAGS = ['En cours', 'Préféré', 'Terminé', 'À lire', 'En pause'] as const;

const isAdultSeries = (g: SeriesGroup) => {
  const txt = `${g.name} ${g.chapters.map((c) => `${c.url || ''} ${c.title || ''}`).join(' ')}`.toLowerCase();
  return /hentai|18\+|nsfw|manhwa18|adult|drunken maniac|milf exchange|soeun|good at football|professor.*secret/i.test(txt);
};

interface LibrarySpaceProps {
  captures: CaptureSummary[];
  loading: boolean;
  error?: string | null;
  onRetry?: () => void | Promise<void>;
  selectedSeriesId: string | null;
  onSelectSeries: (seriesId: string | null) => void;
  onOpenChapter: (capture: CaptureSummary, autoRun?: boolean, openMode?: StudioViewMode) => void;
  onDeleteChapter: (folder: string) => void;
  onAddToDataset: (folder: string) => void;
  onBatchOcr: (folders: string[]) => Promise<void>;
  onSeriesAutoAll?: (folders: string[], seriesName: string, resume?: boolean) => Promise<void>;
  readChapters?: Set<string>;
  onUnmarkChapterRead?: (folder: string) => void;
  onGoToDiscover: () => void;
  onRefreshCaptures?: () => void | Promise<void>;
}

function getChapterShortStatus(c: CaptureSummary): { label: string; tone: 'emerald' | 'indigo' | 'amber' | 'slate' } {
  if (c.has_typeset) return { label: 'AR ✓', tone: 'emerald' };
  if (c.has_translation) return { label: 'Traduit', tone: 'indigo' };
  if (c.has_ocr) return { label: 'OCR', tone: 'amber' };
  return { label: 'Raw', tone: 'slate' };
}

export function LibrarySpace({
  captures,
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
  readChapters,
  onUnmarkChapterRead,
  onGoToDiscover,
  onRefreshCaptures,
}: LibrarySpaceProps) {
  const [query, setQuery] = useState('');
  const [langFilter, setLangFilter] = useState<'ALL' | LangCode>('ALL');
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
  const [checkedFolders, setCheckedFolders] = useState<string[]>([]);
  const [chapterSortAsc, setChapterSortAsc] = useState<boolean>(false);
  const [batchBusy, setBatchBusy] = useState(false);
  const [lockBusy, setLockBusy] = useState(false);
  const [driveStatus, setDriveStatus] = useState<{ installed: boolean; has_credentials: boolean; authorized: boolean }>({
    installed: false,
    has_credentials: false,
    authorized: false,
  });
  const [driveAuthBusy, setDriveAuthBusy] = useState(false);
  const [driveSyncFolder, setDriveSyncFolder] = useState<string | null>(null);
  const [driveMsg, setDriveMsg] = useState<Record<string, string>>({});

  useEffect(() => {
    fetchGDriveStatus().then(setDriveStatus).catch(() => {});
  }, []);

  const handleDriveSync = async (folder: string, force: boolean) => {
    setDriveSyncFolder(folder);
    try {
      const res = await syncCaptureToDrive(folder, force);
      if (res.ok) {
        setDriveMsg((prev) => ({
          ...prev,
          [folder]: res.replaced ? 'Remplacé sur Drive ✓' : 'Envoyé sur Drive ✓',
        }));
      } else {
        setDriveMsg((prev) => ({
          ...prev,
          [folder]: res.reason || 'Vérification échouée',
        }));
      }
      await onRefreshCaptures?.();
    } catch (err) {
      setDriveMsg((prev) => ({
        ...prev,
        [folder]: err instanceof Error ? err.message : 'Erreur Drive',
      }));
    } finally {
      setDriveSyncFolder(null);
    }
  };
  const [coverBusy, setCoverBusy] = useState(false);
  const [detailTab, setDetailTab] = useState<'local' | 'remote'>('local');
  const [remoteData, setRemoteData] = useState<MangaChaptersResponse | null>(null);
  const [loadingRemote, setLoadingRemote] = useState(false);
  const [remoteError, setRemoteError] = useState<string | null>(null);
  const [selectedRemoteUrls, setSelectedRemoteUrls] = useState<string[]>([]);
  const [importingRemoteUrl, setImportingRemoteUrl] = useState<string | null>(null);
  const [remoteBatchProg, setRemoteBatchProg] = useState<{ cur: number; tot: number } | null>(null);

  const seriesGroups = useMemo(() => groupCapturesBySeries(captures), [captures]);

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

  // Check online for newer chapters on every hearted (♥) series whenever Library loads or favorites change
  useEffect(() => {
    const favIds = Object.keys(favorites);
    if (favIds.length === 0 || seriesGroups.length === 0) return;
    const payload = seriesGroups
      .filter((g) => g.id in favorites)
      .map((g) => {
        const localMax = Math.max(0, ...g.chapters.map((c) => parseChapterNumber(c.chapter, c.title)));
        const sampleUrl = g.chapters.find((c) => c.url)?.url || '';
        return {
          series_id: g.id,
          series_name: g.name,
          url: sampleUrl,
          local_max_ch: localMax,
        };
      })
      .filter((x) => x.url);
    if (payload.length === 0) return;
    let alive = true;
    checkSeriesUpdates(payload).then((upd) => {
      if (alive && upd) setOnlineUpdates(upd);
    });
    return () => {
      alive = false;
    };
  }, [favorites, seriesGroups]);
  const filteredGroups = useMemo(() => {
    let base = filterSeriesGroups(seriesGroups, query, langFilter, datasetFilter);
    if (!showAdult) base = base.filter((g) => !isAdultSeries(g));
    if (tagFilter === 'ALL') return base;
    if (tagFilter === 'FAV') return base.filter((g) => g.id in favorites);
    return base.filter((g) => seriesTags[g.id] === tagFilter);
  }, [seriesGroups, query, langFilter, datasetFilter, showAdult, tagFilter, favorites, seriesTags]);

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
    if (seriesSynopses[activeSeries.id]) return;
    const sampleUrl = activeSeries.chapters.find((c) => c.url)?.url || '';
    if (!sampleUrl) return;
    let alive = true;
    fetchRemoteSeriesChapters(sampleUrl, activeSeries.name)
      .then((res) => {
        const text = (res as { synopsis?: string; description?: string }).synopsis ||
          (res as { synopsis?: string; description?: string }).description || '';
        if (alive && text.trim()) {
          setSeriesSynopses((prev) => {
            const next = { ...prev, [activeSeries.id]: text.trim() };
            try {
              localStorage.setItem('scanflow_series_synopsis', JSON.stringify(next));
            } catch {
              // ignore
            }
            return next;
          });
        }
      })
      .catch(() => {});
    return () => {
      alive = false;
    };
  }, [activeSeries, seriesSynopses]);

  const toggleFolderCheck = (folder: string) => {
    setCheckedFolders((prev) =>
      prev.includes(folder) ? prev.filter((f) => f !== folder) : [...prev, folder]
    );
  };

  const handleBatchOcrClick = async () => {
    if (!activeSeries) return;
    const baseChapters =
      checkedFolders.length > 0
        ? activeSeries.chapters.filter((c) => checkedFolders.includes(c.folder))
        : activeSeries.chapters;
    // Sort ascending: lowest chapter number first (Ch. 1 -> Ch. 2 -> ...)
    const targets = [...baseChapters]
      .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title))
      .map((c) => c.folder);
    setBatchBusy(true);
    try {
      await onBatchOcr(targets);
      setCheckedFolders([]);
    } finally {
      setBatchBusy(false);
    }
  };

  // Level 2: Manhwa Detail & Chapter List
  if (activeSeries) {
    const allSelected =
      activeSeries.chapters.length > 0 &&
      activeSeries.chapters.every((c) => checkedFolders.includes(c.folder));

    return (
      <div className="space-y-6">
        {/* Top bar back link */}
        <div className="flex flex-wrap items-center justify-between gap-3">
          <button
            type="button"
            onClick={() => {
              setCheckedFolders([]);
              setDetailTab('local');
              setRemoteData(null);
              setRemoteError(null);
              setSelectedRemoteUrls([]);
              onSelectSeries(null);
            }}
            className="inline-flex items-center gap-2 text-sm font-medium text-slate-600 dark:text-slate-300 hover:text-slate-900 dark:hover:text-white transition-colors whitespace-nowrap"
          >
            <ArrowLeft className="h-4 w-4" aria-hidden="true" />
            <span>Back to Library</span>
          </button>
        </div>

        {/* Hero header with blurred cover backdrop */}
        <section className="relative overflow-hidden rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722]">
          <div className="absolute inset-0 overflow-hidden pointer-events-none">
            <CoverImage
              src={activeSeries.coverUrl}
              alt=""
              className="w-full h-full object-cover opacity-20 dark:opacity-25 blur-2xl scale-110"
            />
            <div className="absolute inset-0 bg-gradient-to-r from-white/95 via-white/85 to-white/60 dark:from-[#0b0d14]/95 dark:via-[#131722]/85 dark:to-[#131722]/60" />
          </div>

          <div className="relative flex flex-col sm:flex-row gap-6 p-6 items-start sm:items-end">
            <div className="group/cover relative w-32 sm:w-40 aspect-[2/3] rounded-lg overflow-hidden border border-slate-200/80 dark:border-[#2a3146] shadow-xl shrink-0">
              <CoverImage
                src={activeSeries.coverUrl}
                alt={activeSeries.name}
                fallbackTitle={activeSeries.name}
                className="w-full h-full object-cover"
              />
              <button
                type="button"
                disabled={coverBusy}
                onClick={async () => {
                  setCoverBusy(true);
                  try {
                    await fetchSeriesCover(
                      activeSeries.name,
                      activeSeries.chapters.map((c) => c.folder)
                    );
                    await onRefreshCaptures?.();
                  } catch {
                    // ignore
                  } finally {
                    setCoverBusy(false);
                  }
                }}
                title="Chercher une couverture HD en ligne pour cette série"
                className="absolute bottom-2 inset-x-2 inline-flex items-center justify-center gap-1 px-2 py-1.5 rounded-md bg-black/75 hover:bg-indigo-600 text-white text-[11px] font-semibold opacity-0 group-hover/cover:opacity-100 focus:opacity-100 transition-all backdrop-blur-xs disabled:opacity-60"
              >
                <ImagePlus className="h-3 w-3" aria-hidden="true" />
                <span>{coverBusy ? 'Recherche...' : 'Cover HD'}</span>
              </button>
            </div>

            <div className="space-y-3 min-w-0 flex-1">
              <div className="flex flex-wrap items-center gap-2 text-xs font-medium text-slate-600 dark:text-slate-400">
                <span className="font-mono-tabular font-semibold text-indigo-600 dark:text-indigo-400">
                  {activeSeries.lang}
                </span>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">{activeSeries.totalChapters} Chapters</span>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">{activeSeries.translatedCount} Translated (AR)</span>
                <span aria-hidden="true">·</span>
                <span className="tabular-nums">{activeSeries.inDatasetCount} in Dataset</span>
              </div>

              <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900 dark:text-white text-balance">
                {activeSeries.name}
              </h1>

              {seriesSynopses[activeSeries.id] && (
                <p
                  dir="auto"
                  className="text-xs sm:text-sm text-slate-600 dark:text-slate-300 leading-relaxed max-w-3xl bg-slate-100/70 dark:bg-[#0f131f]/75 border border-slate-200/70 dark:border-[#23293a] rounded-xl px-3.5 py-2.5"
                >
                  {seriesSynopses[activeSeries.id]}
                </p>
              )}

              <div className="flex flex-wrap items-center gap-2.5 pt-1">
                {activeSeries.chapters.length > 0 && (() => {
                  const asc = [...activeSeries.chapters].sort(
                    (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                  );
                  const nextUnread = asc.find((c) => !readChapters?.has(c.folder)) || activeSeries.chapters[0];
                  const pending = asc.filter((c) => !c.has_typeset);
                  const targets = pending.length > 0 ? pending : asc;
                  const firstTarget = targets[0];
                  const hasPartial = asc.some((c) => (c.has_ocr || c.has_translation) && !c.has_typeset);
                  return (
                    <>
                      <button
                        type="button"
                        onClick={() => onOpenChapter(nextUnread, false, 'lecture')}
                        className="inline-flex items-center gap-2 px-4 py-2.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold shadow-md shadow-indigo-500/20 transition-colors whitespace-nowrap"
                      >
                        <Play className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
                        <span>
                          {asc.some((c) => readChapters?.has(c.folder))
                            ? `Continuer (${formatChapterLabel(nextUnread)})`
                            : `Commencer (${formatChapterLabel(nextUnread)})`}
                        </span>
                      </button>

                      <button
                        type="button"
                        onClick={() => {
                          if (onSeriesAutoAll) {
                            onSeriesAutoAll(
                              targets.map((c) => c.folder),
                              activeSeries.name,
                              true
                            );
                          } else {
                            onOpenChapter(firstTarget, true);
                          }
                        }}
                        title="Traduire automatiquement en Arabe (Turbo 6-slots, reprend sans refaire les pages déjà prêtes)"
                        className={`inline-flex items-center gap-2 px-4 py-2.5 rounded-lg border text-xs font-semibold transition-colors whitespace-nowrap ${
                          hasPartial
                            ? 'border-emerald-500/60 bg-emerald-500/15 text-emerald-600 dark:text-emerald-300 hover:bg-emerald-500/25'
                            : 'border-violet-500/40 bg-violet-500/10 text-violet-700 dark:text-violet-300 hover:bg-violet-500/20'
                        }`}
                      >
                        <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                        <span>
                          {hasPartial
                            ? `Reprendre Turbo AR (${targets.length} ch)`
                            : pending.length > 0
                              ? `Traduire Série (${pending.length} ch)`
                              : `Re-traduire Série (${asc.length} ch)`}
                        </span>
                      </button>

                      <button
                      type="button"
                      onClick={() => toggleFavorite(activeSeries)}
                      title={activeSeries.id in favorites ? 'Retirer des favoris' : 'Suivre (badge NEW sur nouveau chapitre)'}
                      className={`inline-flex items-center gap-1.5 px-3 py-2.5 rounded-lg border text-xs font-semibold transition-colors ${
                        activeSeries.id in favorites
                          ? 'border-rose-500/50 bg-rose-500/15 text-rose-400'
                          : 'border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 text-slate-600 dark:text-slate-300'
                      }`}
                    >
                      <Heart className={`h-3.5 w-3.5 ${activeSeries.id in favorites ? 'fill-rose-500 text-rose-500' : ''}`} />
                      <span>{activeSeries.id in favorites ? 'Suivi ♥' : 'Suivre'}</span>
                    </button>

                    <select
                      aria-label="Tag de lecture"
                      value={seriesTags[activeSeries.id] || ''}
                      onChange={(e) => setSeriesTag(activeSeries.id, e.target.value)}
                      className="px-3 py-2.5 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 text-slate-800 dark:text-slate-100 text-xs font-semibold"
                    >
                      <option value="">Tag: Aucun</option>
                      {SERIES_TAGS.map((t) => (
                        <option key={t} value={t}>
                          {t}
                        </option>
                      ))}
                    </select>

                    <a
                      href={`${API_BASE}/api/series/export-zip?folders=${encodeURIComponent(
                        [...activeSeries.chapters]
                          .sort((a, b) => parseChapterNumber(b.chapter, b.title) - parseChapterNumber(a.chapter, a.title))
                          .map((c) => c.folder)
                          .join(',')
                      )}&series=${encodeURIComponent(activeSeries.name)}`}
                      className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-lg border border-indigo-500/30 bg-indigo-500/10 hover:bg-indigo-500/20 text-indigo-600 dark:text-indigo-300 text-xs font-semibold transition-colors whitespace-nowrap"
                    >
                      <Download className="h-3.5 w-3.5" />
                      <span>Export ZIP</span>
                    </a>
                  </>
                  );
                })()}
              </div>
            </div>
          </div>
        </section>

        {/* Sorted Chapter List with Local vs Site Original Tabs */}
        <section className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden">
          <div className="px-5 py-3 border-b border-slate-200 dark:border-[#23293a] flex flex-wrap items-center justify-between gap-3">
            <div className="inline-flex items-center p-1 rounded-lg bg-slate-100 dark:bg-[#0f131f] border border-slate-200 dark:border-[#23293a]">
              <button
                type="button"
                onClick={() => setDetailTab('local')}
                className={`px-3 py-1.5 rounded-md text-xs font-semibold transition-colors ${
                  detailTab === 'local'
                    ? 'bg-white dark:bg-[#1e2436] text-slate-900 dark:text-white shadow-xs'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                Chapitres Locaux ({activeSeries.chapters.length})
              </button>
              <button
                type="button"
                onClick={async () => {
                  setDetailTab('remote');
                  if (remoteData || loadingRemote) return;
                  setLoadingRemote(true);
                  setRemoteError(null);
                  try {
                    const sampleUrl = activeSeries.chapters.find((c) => c.url)?.url || '';
                    const data = await fetchRemoteSeriesChapters(activeSeries.name, sampleUrl);
                    setRemoteData(data);
                  } catch (err) {
                    setRemoteError(err instanceof Error ? err.message : 'Erreur lors du chargement du site original');
                  } finally {
                    setLoadingRemote(false);
                  }
                }}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-xs font-semibold transition-colors ${
                  detailTab === 'remote'
                    ? 'bg-indigo-600 text-white shadow-xs'
                    : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-white'
                }`}
              >
                <Globe className="h-3.5 w-3.5" />
                <span>Site Original ({remoteData ? remoteData.chapters.length : 'En ligne'})</span>
              </button>
            </div>
            {detailTab === 'local' ? (
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  onClick={() => setChapterSortAsc((v) => !v)}
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
                >
                  {chapterSortAsc ? '↑ Ch. 1 → Max' : '↓ Récents d\u2019abord'}
                </button>
                <button
                  type="button"
                  onClick={() =>
                    setCheckedFolders(allSelected ? [] : activeSeries.chapters.map((c) => c.folder))
                  }
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
                >
                  {allSelected ? 'Tout désélectionner' : 'Tout sélectionner'}
                </button>
                {checkedFolders.length > 0 && onSeriesAutoAll && (
                  <button
                    type="button"
                    onClick={() => {
                      const ordered = activeSeries.chapters
                        .filter((c) => checkedFolders.includes(c.folder))
                        .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title))
                        .map((c) => c.folder);
                      onSeriesAutoAll(ordered, activeSeries.name, true);
                      setCheckedFolders([]);
                    }}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-[11px] font-semibold whitespace-nowrap"
                  >
                    <Sparkles className="h-3 w-3" />
                    <span>Auto AR ({checkedFolders.length})</span>
                  </button>
                )}
                {checkedFolders.length > 0 && (
                  <button
                    type="button"
                    onClick={handleBatchOcrClick}
                    disabled={batchBusy}
                    className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg bg-slate-800 dark:bg-[#22293e] hover:bg-slate-700 text-white text-[11px] font-semibold disabled:opacity-50 whitespace-nowrap"
                  >
                    <Layers className="h-3 w-3" />
                    <span>{batchBusy ? 'OCR...' : `Batch OCR (${checkedFolders.length})`}</span>
                  </button>
                )}
              </div>
            ) : (
              <span className="text-xs text-slate-500 dark:text-slate-400">
                Chapitres disponibles sur le site source
              </span>
            )}
          </div>

          {detailTab === 'remote' ? (
            <div className="p-4 space-y-3">
              {loadingRemote ? (
                <div className="py-12 flex items-center justify-center gap-2 text-xs text-slate-500">
                  <Loader2 className="h-4 w-4 animate-spin" />
                  <span>Chargement des chapitres depuis le site original...</span>
                </div>
              ) : remoteError ? (
                <div className="py-8 text-center space-y-2">
                  <p className="text-xs text-rose-400">{remoteError}</p>
                  <button
                    type="button"
                    onClick={() => {
                      setRemoteData(null);
                      setRemoteError(null);
                      setDetailTab('remote');
                    }}
                    className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 text-white"
                  >
                    Réessayer
                  </button>
                </div>
              ) : !remoteData || remoteData.chapters.length === 0 ? (
                <p className="py-10 text-center text-xs text-slate-500">Aucun chapitre trouvé sur le site original.</p>
              ) : (
                <>
                  <div className="flex flex-wrap items-center justify-between gap-2 pb-2 border-b border-slate-200 dark:border-[#23293a]">
                    <div className="flex items-center gap-2">
                      <button
                        type="button"
                        disabled={Boolean(remoteBatchProg)}
                        onClick={() => {
                          const all = remoteData.chapters.map((c) => c.url);
                          setSelectedRemoteUrls(selectedRemoteUrls.length === all.length ? [] : all);
                        }}
                        className="px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200"
                      >
                        {selectedRemoteUrls.length === remoteData.chapters.length ? 'Tout désélectionner' : 'Tout sélectionner'}
                      </button>
                      <span className="text-[11px] text-slate-500">{selectedRemoteUrls.length} sélectionné(s)</span>
                    </div>
                    <button
                      type="button"
                      disabled={selectedRemoteUrls.length === 0 || Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
                      onClick={async () => {
                        const targets = [...remoteData.chapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                          (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                        );
                        setRemoteBatchProg({ cur: 0, tot: targets.length });
                        for (let i = 0; i < targets.length; i++) {
                          const ch = targets[i];
                          setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                          setImportingRemoteUrl(ch.url);
                          try {
                            const ext = await extractChapterUrl(ch.url);
                            if (!ext.cloudflare_blocked && ext.images.length > 0) {
                              await importChapterToWorkspace({
                                title: `${activeSeries.name} — ${ch.title}`,
                                url: ch.url,
                                lang: activeSeries.lang === 'ZH' ? 'ch' : activeSeries.lang === 'EN' ? 'en' : 'korean',
                                series: activeSeries.name,
                                chapter: ch.chapter,
                                cover_url: activeSeries.coverUrl || undefined,
                                images: ext.images.map((u) => ({ url: u })),
                              });
                              onRefreshCaptures?.();
                            }
                          } catch {
                            // continue
                          }
                        }
                        setImportingRemoteUrl(null);
                        setRemoteBatchProg(null);
                        setSelectedRemoteUrls([]);
                      }}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-45"
                    >
                      <Download className="h-3.5 w-3.5" />
                      <span>
                        {remoteBatchProg
                          ? `Import ${remoteBatchProg.cur}/${remoteBatchProg.tot}...`
                          : `Importer (${selectedRemoteUrls.length}) ↑`}
                      </span>
                    </button>

                    <button
                      type="button"
                      disabled={selectedRemoteUrls.length === 0 || Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
                      onClick={async () => {
                        const targets = [...remoteData.chapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                          (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                        );
                        const lang = activeSeries.lang === 'ZH' ? 'ch' : activeSeries.lang === 'EN' ? 'en' : 'korean';
                        setRemoteBatchProg({ cur: 0, tot: targets.length });
                        for (let i = 0; i < targets.length; i++) {
                          const ch = targets[i];
                          setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                          setImportingRemoteUrl(ch.url);
                          try {
                            const ext = await extractChapterUrl(ch.url);
                            if (!ext.cloudflare_blocked && ext.images.length > 0) {
                              const imp = await importChapterToWorkspace({
                                title: `${activeSeries.name} — ${ch.title}`,
                                url: ch.url,
                                lang,
                                series: activeSeries.name,
                                chapter: ch.chapter,
                                cover_url: activeSeries.coverUrl || undefined,
                                images: ext.images.map((u) => ({ url: u })),
                              });
                              onRefreshCaptures?.();
                              if (imp?.folder) {
                                await startPipelineJob({
                                  folder: imp.folder,
                                  lang,
                                  series: activeSeries.name,
                                  auto_stitch: true,
                                  run_ocr: true,
                                  run_translate: true,
                                  run_typeset: true,
                                  stream_pages: true,
                                  ctx_window: 1,
                                  workers: 4,
                                });
                              }
                            }
                          } catch {
                            // continue
                          }
                        }
                        setImportingRemoteUrl(null);
                        setRemoteBatchProg(null);
                        setSelectedRemoteUrls([]);
                      }}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-45"
                    >
                      <Sparkles className="h-3.5 w-3.5" />
                      <span>Importer & Auto All ({selectedRemoteUrls.length}) ↑</span>
                    </button>
                  </div>
                  <div className="max-h-[520px] overflow-y-auto space-y-2 pr-1">
                    {remoteData.chapters.map((ch) => {
                      const alreadyLocal = activeSeries.chapters.some(
                        (loc) => loc.url === ch.url || (ch.chapter && String(loc.chapter) === String(ch.chapter))
                      );
                      const checked = selectedRemoteUrls.includes(ch.url);
                      const busy = importingRemoteUrl === ch.url;
                      return (
                        <div
                          key={ch.url}
                          className="flex items-center justify-between gap-3 px-3 py-2 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f]"
                        >
                          <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={checked}
                              disabled={Boolean(remoteBatchProg)}
                              onChange={() =>
                                setSelectedRemoteUrls((prev) =>
                                  prev.includes(ch.url) ? prev.filter((u) => u !== ch.url) : [...prev, ch.url]
                                )
                              }
                              className="h-4 w-4 rounded text-indigo-600 focus:ring-indigo-500 shrink-0"
                            />
                            <span className="text-xs font-medium text-slate-800 dark:text-slate-200 truncate">
                              {ch.title}
                            </span>
                            {alreadyLocal && (
                              <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px] font-semibold shrink-0">
                                <Check className="h-3 w-3" />
                                Téléchargé
                              </span>
                            )}
                          </label>
                          <button
                            type="button"
                            disabled={Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
                            onClick={async () => {
                              setImportingRemoteUrl(ch.url);
                              try {
                                const ext = await extractChapterUrl(ch.url);
                                if (!ext.cloudflare_blocked && ext.images.length > 0) {
                                  await importChapterToWorkspace({
                                    title: `${activeSeries.name} — ${ch.title}`,
                                    url: ch.url,
                                    lang: activeSeries.lang === 'ZH' ? 'ch' : activeSeries.lang === 'EN' ? 'en' : 'korean',
                                    series: activeSeries.name,
                                    chapter: ch.chapter,
                                    cover_url: activeSeries.coverUrl || undefined,
                                    images: ext.images.map((u) => ({ url: u })),
                                  });
                                  await onRefreshCaptures?.();
                                }
                              } finally {
                                setImportingRemoteUrl(null);
                              }
                            }}
                            className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50 shrink-0"
                          >
                            <Download className="h-3 w-3" />
                            <span>{busy ? '...' : alreadyLocal ? 'Re-sauver' : 'Sauver'}</span>
                          </button>
                        </div>
                      );
                    })}
                  </div>
                </>
              )}
            </div>
          ) : (
          <div className="divide-y divide-slate-200/80 dark:divide-[#1f2536]">
            {(chapterSortAsc ? [...activeSeries.chapters].reverse() : activeSeries.chapters).map((chapter) => {
              const isChecked = checkedFolders.includes(chapter.folder);
              return (
                <div
                  key={chapter.folder}
                  className="flex flex-col lg:flex-row lg:items-center justify-between gap-4 px-5 py-3.5 hover:bg-slate-50/90 dark:hover:bg-[#181d2b] transition-colors"
                >
                  <div className="flex items-start sm:items-center gap-3.5 min-w-0">
                    <label className="flex items-center mt-0.5 sm:mt-0 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={isChecked}
                        onChange={() => toggleFolderCheck(chapter.folder)}
                        aria-label={`Select ${chapter.title}`}
                        className="h-4 w-4 rounded border-slate-300 dark:border-[#323a52] bg-white dark:bg-[#0b0d14] text-indigo-600 focus:ring-indigo-500"
                      />
                    </label>

                    <div className="min-w-0">
                      <div className="flex flex-wrap items-center gap-2">
                        <button
                          type="button"
                          onClick={() => onOpenChapter(chapter, false, 'lecture')}
                          className={`text-sm font-semibold transition-colors text-left truncate max-w-md ${
                            readChapters?.has(chapter.folder)
                              ? 'text-rose-500 dark:text-rose-400 hover:text-rose-400'
                              : 'text-slate-900 dark:text-slate-100 hover:text-indigo-600 dark:hover:text-indigo-400'
                          }`}
                        >
                          {formatChapterLabel(chapter)} — {chapter.title}
                        </button>
                        {readChapters?.has(chapter.folder) && (
                          <button
                            type="button"
                            onClick={() => onUnmarkChapterRead?.(chapter.folder)}
                            title="Cliquer pour retirer 'Lu'"
                            className="px-1.5 py-0.5 rounded bg-rose-500/15 hover:bg-rose-500/30 text-rose-500 dark:text-rose-400 text-[10px] font-bold transition-colors"
                          >
                            Lu ×
                          </button>
                        )}
                        {chapter.local_images_purged && (
                          <span
                            title="Images locales libérées après 3j (JSON conservé pour training · restauration auto depuis Drive)"
                            className="px-1.5 py-0.5 rounded bg-violet-500/15 text-violet-500 dark:text-violet-300 text-[10px] font-bold"
                          >
                            ☁️ Sur Drive (PC libéré)
                          </span>
                        )}
                        {!chapter.local_images_purged && chapter.drive_status === 'synced_ar' && (
                          <span
                            title={chapter.drive_verify_reason || 'Traduit AR vérifié & envoyé sur Google Drive'}
                            className="px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 text-[10px] font-bold"
                          >
                            ☁️ Drive AR ✓
                          </span>
                        )}
                        {!chapter.local_images_purged && chapter.drive_status === 'synced_raw' && (
                          <span
                            title="Version Raw synchronisée sur Google Drive"
                            className="px-1.5 py-0.5 rounded bg-sky-500/15 text-sky-600 dark:text-sky-400 text-[10px] font-bold"
                          >
                            ☁️ Drive Raw
                          </span>
                        )}
                        {chapter.drive_status === 'verify_failed' && (
                          <span
                            title={chapter.drive_verify_reason || 'Vérification OCR échouée — non envoyé sur Drive'}
                            className="px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-300 text-[10px] font-bold"
                          >
                            ⚠ Drive bloqué
                          </span>
                        )}
                        {driveMsg[chapter.folder] && (
                          <span className="text-[10px] font-medium text-indigo-500 dark:text-indigo-300">
                            {driveMsg[chapter.folder]}
                          </span>
                        )}
                      </div>

                      {/* Clean unboxed pipeline status metadata */}
                      <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs text-slate-500 dark:text-slate-400">
                        <span className="font-mono-tabular">{chapter.image_count} pages</span>
                        <span aria-hidden="true">·</span>
                        <span className={chapter.has_prepared ? 'text-slate-700 dark:text-slate-300 font-medium' : 'opacity-50'}>
                          Stitched {chapter.has_prepared ? '✓' : '—'}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className={chapter.has_ocr ? 'text-amber-600 dark:text-amber-400 font-medium' : 'opacity-50'}>
                          OCR {chapter.has_ocr ? '✓' : '—'}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className={chapter.has_translation ? 'text-indigo-600 dark:text-indigo-400 font-medium' : 'opacity-50'}>
                          AR {chapter.has_translation ? '✓' : '—'}
                        </span>
                        <span aria-hidden="true">·</span>
                        <span className={chapter.has_typeset ? 'text-emerald-600 dark:text-emerald-400 font-medium' : 'opacity-50'}>
                          Typeset {chapter.has_typeset ? '✓' : '—'}
                        </span>
                        {chapter.in_dataset && (
                          <>
                            <span aria-hidden="true">·</span>
                            <span className="text-violet-600 dark:text-violet-400 font-medium">Dataset ✓</span>
                          </>
                        )}
                      </div>
                    </div>
                  </div>

                  {/* One-click actions */}
                  <div className="flex flex-wrap items-center gap-2 shrink-0 pl-7 lg:pl-0">
                    <button
                      type="button"
                      onClick={() => onOpenChapter(chapter, false, 'webtoon')}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-medium bg-slate-100 dark:bg-[#1e2436] hover:bg-slate-200 dark:hover:bg-[#272f47] text-slate-800 dark:text-slate-100 transition-colors whitespace-nowrap"
                    >
                      <BookOpen className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>Open in Studio</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => onOpenChapter(chapter, true)}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600/10 dark:bg-indigo-500/15 hover:bg-indigo-600/20 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-300 border border-indigo-500/25 transition-colors whitespace-nowrap"
                    >
                      <Play className="h-3 w-3 fill-current" aria-hidden="true" />
                      <span>Auto All</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => onAddToDataset(chapter.folder)}
                      disabled={chapter.in_dataset}
                      className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-medium border border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1e2436] disabled:opacity-45 transition-colors whitespace-nowrap"
                    >
                      {chapter.in_dataset ? (
                        <>
                          <Check className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                          <span>In Dataset</span>
                        </>
                      ) : (
                        <>
                          <Database className="h-3.5 w-3.5" aria-hidden="true" />
                          <span>+ Dataset</span>
                        </>
                      )}
                    </button>

                    <button
                      type="button"
                      disabled={driveSyncFolder === chapter.folder || chapter.local_images_purged}
                      onClick={() => handleDriveSync(chapter.folder, false)}
                      title="Vérifier OCR (AR) et envoyer/remplacer sur Google Drive"
                      className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold border border-sky-500/35 bg-sky-500/10 hover:bg-sky-500/20 text-sky-600 dark:text-sky-300 disabled:opacity-45 transition-colors whitespace-nowrap"
                    >
                      <CloudUpload className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>{driveSyncFolder === chapter.folder ? '...' : 'Envoyer'}</span>
                    </button>

                    <button
                      type="button"
                      disabled={driveSyncFolder === chapter.folder || chapter.local_images_purged}
                      onClick={() => handleDriveSync(chapter.folder, true)}
                      title="Forcer l'envoi sur Google Drive sans vérification OCR (remplace l'ancien fichier)"
                      className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg text-xs font-semibold border border-amber-500/35 bg-amber-500/10 hover:bg-amber-500/20 text-amber-600 dark:text-amber-300 disabled:opacity-45 transition-colors whitespace-nowrap"
                    >
                      <Zap className="h-3 w-3" aria-hidden="true" />
                      <span>Force</span>
                    </button>

                    <button
                      type="button"
                      onClick={() => onDeleteChapter(chapter.folder)}
                      title="Supprimer les images (conserve les données JSON pour l'entraînement)"
                      aria-label={`Delete ${chapter.title}`}
                      className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                    >
                      <Trash2 className="h-4 w-4" aria-hidden="true" />
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
          )}
        </section>
      </div>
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

          <button
            type="button"
            disabled={driveAuthBusy}
            onClick={async () => {
              if (driveStatus.authorized) return;
              setDriveAuthBusy(true);
              try {
                await authorizeGDrive();
                const st = await fetchGDriveStatus();
                setDriveStatus(st);
              } catch (err) {
                alert(err instanceof Error ? err.message : 'Erreur connexion Google Drive');
              } finally {
                setDriveAuthBusy(false);
              }
            }}
            title={
              driveStatus.authorized
                ? 'Google Drive (5 To) connecté — upload automatique actif'
                : 'Connecter votre compte Google Drive (OAuth gratuit)'
            }
            className={`inline-flex items-center gap-1.5 px-3 py-2 text-xs font-semibold rounded-lg border transition-colors whitespace-nowrap ${
              driveStatus.authorized
                ? 'border-sky-500/40 bg-sky-500/15 text-sky-600 dark:text-sky-300'
                : 'border-indigo-500/40 bg-indigo-600 hover:bg-indigo-500 text-white'
            } disabled:opacity-50`}
          >
            <Cloud className="h-3.5 w-3.5" aria-hidden="true" />
            <span>
              {driveAuthBusy
                ? 'Connexion...'
                : driveStatus.authorized
                  ? 'Drive 5 To ✓'
                  : 'Connecter Drive'}
            </span>
          </button>

          <button
            type="button"
            disabled={lockBusy || captures.length === 0}
            onClick={async () => {
              setLockBusy(true);
              try {
                await lockAllCaptures();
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
            {(['ALL', 'KR', 'ZH', 'EN'] as const).map((lang) => (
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
      {!loading && !error && continueReadingItems.length > 0 && (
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
      )}

      {/* Loading skeleton */}
      {loading ? (
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 xl:grid-cols-6 gap-4 sm:gap-5">
          {Array.from({ length: 6 }).map((_, i) => (
            <div key={i} className="space-y-2.5 animate-pulse">
              <div className="aspect-[2/3] rounded-xl bg-slate-200 dark:bg-[#1a2030]" />
              <div className="h-4 w-3/4 rounded bg-slate-200 dark:bg-[#1a2030]" />
              <div className="h-7 w-full rounded bg-slate-200 dark:bg-[#1a2030]" />
            </div>
          ))}
        </div>
      ) : error ? (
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
      ) : filteredGroups.length === 0 ? (
        <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] bg-white/50 dark:bg-[#131722]/50 py-16 px-6 text-center">
          <BookOpen className="h-9 w-9 mx-auto text-slate-400 dark:text-slate-500 mb-3" aria-hidden="true" />
          <h2 className="text-base font-semibold text-slate-900 dark:text-white">
            {captures.length === 0 ? 'Your library is empty' : 'No matching Manhwa found'}
          </h2>
          <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-sm mx-auto">
            {captures.length === 0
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
      ) : (
        /* Responsive 2:3 vertical poster grid: 2 cols mobile -> 6 cols desktop */
        <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 xl:grid-cols-6 gap-4 sm:gap-5">
          {filteredGroups.map((series) => {
            // Red border ONLY when ALL chapters in this series have been read in Lecture mode
            const seriesRead = series.chapters.length > 0 && series.chapters.every((c) => readChapters?.has(c.folder));
            const isFav = series.id in favorites;
            const upd = onlineUpdates[series.id];
            const hasNew = Boolean(isFav && upd && upd.has_new);
            const seriesTag = seriesTags[series.id];
            return (
            <article key={series.id} className="group flex flex-col relative">
              {/* Heart favorite button on poster corner */}
              <button
                type="button"
                onClick={(e) => {
                  e.stopPropagation();
                  toggleFavorite(series);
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
                  src={series.coverUrl}
                  alt={series.name}
                  fallbackTitle={series.name}
                  className="h-full w-full object-cover transition-transform duration-300 ease-out group-hover:scale-[1.04]"
                />
                {/* Scrim overlay for contrast */}
                <div className="absolute inset-0 bg-gradient-to-t from-black/80 via-black/15 to-black/35 pointer-events-none" />

                {/* Top corner metadata */}
                <div className="absolute top-2.5 left-2.5 right-10 flex items-center gap-1.5 text-[11px] font-semibold tracking-wide text-white">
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
                </div>

                {/* Bottom hover prompt */}
                <div className="absolute bottom-2.5 inset-x-2.5 flex items-center justify-between text-[11px] text-slate-200 opacity-90">
                  <span className="tabular-nums">
                    {series.translatedCount}/{series.totalChapters} AR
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
                {series.name}
              </button>

              {/* Latest 2 clickable chapters */}
              <div className="mt-2 space-y-1.5">
                {series.latestChapters.map((chap) => {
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
                        {formatChapterLabel(chap)}
                      </span>
                      <span className={`text-[10px] font-bold whitespace-nowrap shrink-0 ${statusTone}`}>
                        {st.label}
                      </span>
                    </button>
                  );
                })}
              </div>
            </article>
            );
          })}
        </div>
      )}
    </div>
  );
}
