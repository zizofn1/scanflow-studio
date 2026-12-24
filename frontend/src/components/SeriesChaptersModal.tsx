import { useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  Database,
  Download,
  ExternalLink,
  EyeOff,
  Loader2,
  Play,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import type {
  CaptureSummary,
  MangaChaptersResponse,
  MangaSearchResult,
  SeriesGroup,
} from '../types/scanflow';
import {
  fetchCachedMangaChapters,
  fetchMangaChapters,
  saveCachedMangaChapters,
  trackDownloadJob,
} from '../services/api';
import {
  extractAndImportChapter,
  fetchChaptersViaExtension,
  isKnownCloudflareUrl,
  isWebtoonSnapInstalled,
  sanitizeSynopsis,
  type ExtChaptersPhase,
} from '../utils/extensionBridge';
import { toConcretePipelineLang } from '../utils/lang';
import {
  DATASET_CATEGORIES,
  normalizeCategoryId,
  UNCATEGORIZED_LABEL,
  type CategoryOrEmpty,
} from '../utils/categories';
import {
  applyGroupFilter,
  buildImportedChapterMatcher,
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
  extractAvailableGroups,
  normalizeCanonicalChapterKey,
  parseRangeInput,
  selectChaptersByRange,
} from '../utils/chapterHelpers';
import { REQUIRED_EXTENSION_VERSION, useExtensionVersion } from '../hooks/useExtensionVersion';

export const TAG_OPTIONS = [
  { id: 'plan', label: '📌 À lire', badgeClass: 'bg-sky-600 text-white' },
  { id: 'reading', label: '📖 En cours', badgeClass: 'bg-emerald-600 text-white' },
  { id: 'completed', label: '✅ Terminé', badgeClass: 'bg-violet-600 text-white' },
  { id: 'hidden', label: '🚫 Masqué', badgeClass: 'bg-rose-600 text-white' },
] as const;

export type TagId = (typeof TAG_OPTIONS)[number]['id'];
export type TagFilterId = 'all' | TagId;

export const getTagKey = (item: Pick<MangaSearchResult, 'url' | 'title'>) =>
  item.url || item.title.toLowerCase();

interface SeriesChaptersModalProps {
  series: MangaSearchResult | null;
  libraryGroups?: SeriesGroup[];
  onClose: () => void;
  onImportedChapter: (capture: CaptureSummary, openNow: boolean, autoTranslate?: boolean) => Promise<void>;
  onNotify: (title: string, message: string, tone?: 'info' | 'success' | 'warning' | 'error') => void;
}

type ExtFetchPhase = ExtChaptersPhase;

const formatCacheAge = (ageSec?: number): string => {
  if (ageSec === undefined || ageSec < 60) return "à l'instant";
  if (ageSec < 3600) return `il y a ${Math.round(ageSec / 60)} min`;
  const hrs = Math.round((ageSec / 3600) * 10) / 10;
  return `il y a ${hrs} h`;
};

/** Modal for inspecting chapters of a catalog series and importing them into the workspace. */
export function SeriesChaptersModal({
  series,
  libraryGroups = [],
  onClose,
  onImportedChapter,
  onNotify,
}: SeriesChaptersModalProps) {
  const extVersion = useExtensionVersion();
  const [chaptersData, setChaptersData] = useState<MangaChaptersResponse | null>(null);
  const [loadingChapters, setLoadingChapters] = useState(false);
  const [busyChapterUrl, setBusyChapterUrl] = useState<string | null>(null);
  const [selectedChapterUrls, setSelectedChapterUrls] = useState<string[]>([]);
  const [importedChapterUrls, setImportedChapterUrls] = useState<string[]>([]);
  const [importedChapterKeys, setImportedChapterKeys] = useState<string[]>([]);
  const [batchProgress, setBatchProgress] = useState<{ cur: number; tot: number } | null>(null);
  const [extExtractStatus, setExtExtractStatus] = useState<{
    title: string;
    progress: number;
    statusText: string;
    captchaDetected?: boolean;
  } | null>(null);

  // SITE-06 state: search, group filter, range, hide already imported, refresh, extension status
  const [chapterSearch, setChapterSearch] = useState('');
  const [selectedGroup, setSelectedGroup] = useState('auto');
  const [rangeInput, setRangeInput] = useState('');
  const [hideImported, setHideImported] = useState(false);
  const [selectedCategory, setSelectedCategory] = useState<CategoryOrEmpty>('');
  const [refreshTrigger, setRefreshTrigger] = useState(0);
  const forceRefreshRef = useRef(false);
  const [extPhase, setExtPhase] = useState<ExtFetchPhase>({ phase: 'idle', message: '' });

  // Reset modal-local filters whenever a new series is opened
  useEffect(() => {
    setChapterSearch('');
    setSelectedGroup('auto');
    setRangeInput('');
    setHideImported(false);
    setImportedChapterKeys([]);
    setExtPhase({ phase: 'idle', message: '' });
    forceRefreshRef.current = false;
    const targetName = (series?.title || '').trim().toLowerCase();
    const matched = targetName
      ? libraryGroups.find((g) => g.name.trim().toLowerCase() === targetName)
      : undefined;
    setSelectedCategory(normalizeCategoryId(matched?.category));
  }, [series?.url, series?.title, libraryGroups]);

  useEffect(() => {
    if (!series) {
      setChaptersData(null);
      setSelectedChapterUrls([]);
      setExtPhase({ phase: 'idle', message: '' });
      return;
    }

    const forceRefresh = forceRefreshRef.current;
    forceRefreshRef.current = false;

    const controller = new AbortController();
    let cancelled = false;
    setChaptersData(null);
    setSelectedChapterUrls([]);
    setLoadingChapters(true);
    setExtPhase({ phase: 'idle', message: '' });

    const triggerExtFetch = async (refresh: boolean, fallbackData?: MangaChaptersResponse) => {
      const extRes = await fetchChaptersViaExtension(series.url, {
        refresh,
        signal: controller.signal,
        onStatus: (st) => {
          if (!cancelled) setExtPhase(st);
        },
      });
      if (cancelled || extRes.cancelled) return;
      setLoadingChapters(false);
      setExtPhase({ phase: 'idle', message: '' });

      if (extRes.ok && extRes.chapters.length > 0) {
        if (!extRes.cached && series.url) {
          saveCachedMangaChapters({
            url: series.url,
            title: extRes.title || series.title,
            chapters: extRes.chapters,
            source: 'extension',
            pages_scanned: extRes.pagesScanned,
          }).catch(() => {});
        }
        setChaptersData({
          ok: true,
          title: extRes.title || series.title,
          series_url: series.url,
          chapters: extRes.chapters,
          cloudflare_blocked: false,
          cached: true,
          cache_source: 'extension',
          cache_age_sec: 0,
        });
        onNotify('WebtoonSnap', `${extRes.chapters.length} chapitres récupérés via votre navigateur.`, 'success');
      } else {
        setChaptersData(
          extRes.timedOut && fallbackData
            ? { ...fallbackData, cloudflare_blocked: true }
            : {
                ok: false,
                title: extRes.title || series.title,
                series_url: series.url,
                chapters: [],
                cloudflare_blocked: Boolean(extRes.captchaDetected || extRes.timedOut),
              }
        );
        if (extRes.error && !extRes.timedOut) {
          onNotify('WebtoonSnap', extRes.error, 'warning');
        }
      }
    };

    const run = async () => {
      // 1. Cache-first lookup (6h backend cache) unless user clicked Refresh
      if (!forceRefresh && series.url) {
        try {
          const cachedRes = await fetchCachedMangaChapters(series.url);
          if (cancelled) return;
          if (cachedRes.hit && Array.isArray(cachedRes.chapters) && cachedRes.chapters.length > 0) {
            setChaptersData({
              ok: true,
              title: cachedRes.title || series.title,
              series_url: cachedRes.series_url || series.url,
              synopsis: sanitizeSynopsis(cachedRes.synopsis) || undefined,
              description: sanitizeSynopsis(cachedRes.description) || undefined,
              chapters: cachedRes.chapters,
              total: cachedRes.total ?? cachedRes.chapters.length,
              cloudflare_blocked: false,
              cached: true,
              cache_source: cachedRes.cache_source || 'extension',
              cached_at: cachedRes.cached_at,
              cache_age_sec: cachedRes.cache_age_sec,
            });
            setLoadingChapters(false);
            return;
          }
        } catch {
          // Proceed with live fetch if cache endpoint is unreachable
        }
      }

      if (cancelled) return;

      // 2. Fast path for known CF hosts when WebtoonSnap extension is installed
      if (isKnownCloudflareUrl(series.url || '') && extVersion.installed) {
        await triggerExtFetch(forceRefresh);
        return;
      }

      // 3. Backend fetch (passes ?refresh=true when Refresh button was clicked)
      try {
        const data = await fetchMangaChapters(series, { refresh: forceRefresh });
        if (cancelled) return;
        const isCf =
          Boolean(data.cloudflare_blocked) ||
          (data.chapters.length === 0 && isKnownCloudflareUrl(series.url || ''));
        if (isCf && series.url && extVersion.installed) {
          await triggerExtFetch(forceRefresh, data);
          return;
        }
        setChaptersData(data);
        setLoadingChapters(false);
      } catch (err) {
        if (!cancelled) {
          setLoadingChapters(false);
          onNotify('Chapters error', err instanceof Error ? err.message : 'Unable to fetch chapters', 'error');
        }
      }
    };

    void run();

    return () => {
      cancelled = true;
      controller.abort();
    };
  }, [series, refreshTrigger, extVersion.installed, onNotify]);

  const availableGroups = useMemo(() => {
    if (!chaptersData) return [];
    return extractAvailableGroups(chaptersData.chapters);
  }, [chaptersData]);

  const resolvedChapters = useMemo(() => {
    if (!chaptersData) return [];
    return applyGroupFilter(chaptersData.chapters, selectedGroup);
  }, [chaptersData, selectedGroup]);

  // Build matcher for already-imported chapters by URL OR canonical chapter number in current series
  const importedMatcher = useMemo(
    () =>
      buildImportedChapterMatcher(
        libraryGroups,
        series?.title || '',
        importedChapterUrls,
        importedChapterKeys
      ),
    [libraryGroups, series?.title, importedChapterUrls, importedChapterKeys]
  );

  const importedCountInSeries = useMemo(() => {
    return resolvedChapters.reduce(
      (acc, ch) => acc + (importedMatcher.isImported(ch) ? 1 : 0),
      0
    );
  }, [resolvedChapters, importedMatcher]);

  const visibleChapters = useMemo(() => {
    const q = chapterSearch.trim().toLowerCase();
    return resolvedChapters.filter((ch) => {
      if (hideImported && importedMatcher.isImported(ch)) {
        return false;
      }
      if (!q) return true;
      return (
        (ch.title || '').toLowerCase().includes(q) ||
        (ch.chapter || '').toLowerCase().includes(q) ||
        (ch.group || '').toLowerCase().includes(q)
      );
    });
  }, [resolvedChapters, chapterSearch, hideImported, importedMatcher]);

  if (!series) return null;

  const handleRefresh = () => {
    if (loadingChapters) return;
    forceRefreshRef.current = true;
    setRefreshTrigger((n) => n + 1);
  };

  const applyRangeSelection = (rawRange: string) => {
    const parsed = parseRangeInput(rawRange);
    const matched = selectChaptersByRange(visibleChapters, rawRange);
    if (!parsed || !matched) {
      onNotify('Plage invalide', 'Exemple attendu : 1-20 ou 5', 'warning');
      return;
    }
    const [minCh, maxCh] = parsed;
    setSelectedChapterUrls(matched);
    if (matched.length === 0) {
      onNotify('Aucun chapitre', `Aucun chapitre visible dans la plage ${minCh}-${maxCh}.`, 'info');
    }
  };

  const handleImportChapter = async (
    ch: { title: string; chapter: string; url: string },
    openNow: boolean,
    autoTranslate = false
  ) => {
    setBusyChapterUrl(ch.url);
    const tracked = await trackDownloadJob({
      series: `${series.title} — ${ch.title}`,
      status: 'running',
      current: 0,
      total: 1,
      pct: 15,
      message: `Extraction & téléchargement de ${ch.title}...`,
    });
    try {
      const pipelineLang = toConcretePipelineLang(series.lang);
      const res = await extractAndImportChapter({
        url: ch.url,
        title: `${series.title} — ${ch.title}`,
        series: series.title,
        chapter: ch.chapter,
        lang: pipelineLang,
        category: selectedCategory || undefined,
        coverUrl: series.cover || undefined,
        extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
        onProgress: (st) => {
          if (st.via === 'extension') {
            setExtExtractStatus({
              title: ch.title,
              progress: st.progress,
              statusText: st.statusText,
              captchaDetected: st.captchaDetected,
            });
          }
          if (tracked.job_id) {
            trackDownloadJob({
              job_id: tracked.job_id,
              status: 'running',
              current: 0,
              total: 1,
              pct: Math.max(5, Math.min(99, st.progress)),
              message: st.statusText,
            });
          }
        },
      });
      if (!res.ok) {
        if (tracked.job_id) {
          trackDownloadJob({
            job_id: tracked.job_id,
            status: 'error',
            pct: 0,
            message: res.blocked ? 'Extraction bloquée (Cloudflare ou 0 images)' : res.error,
          });
        }
        onNotify(
          res.blocked ? 'Extraction bloquée' : 'WebtoonSnap',
          res.error,
          'warning'
        );
        return;
      }
      onNotify(
        autoTranslate ? 'Importé + Traduction Turbo lancée' : 'Chapitre importé',
        `${ch.title} (${res.imageCount} pages${res.via === 'extension' ? ' via WebtoonSnap' : ''}) verrouillé dans Vault.`,
        'success'
      );
      if (tracked.job_id) {
        trackDownloadJob({
          job_id: tracked.job_id,
          folder: res.folder,
          status: 'done',
          current: 1,
          total: 1,
          pct: 100,
          message: `Importé: ${ch.title} (${res.imageCount} pages)`,
        });
      }
      setImportedChapterUrls((prev) => (prev.includes(ch.url) ? prev : [...prev, ch.url]));
      const canonKey = normalizeCanonicalChapterKey(ch.chapter);
      if (canonKey !== null) {
        setImportedChapterKeys((prev) => (prev.includes(canonKey) ? prev : [...prev, canonKey]));
      }
      if (openNow || autoTranslate) {
        onClose();
      }
      await onImportedChapter(res.capture, openNow || autoTranslate, autoTranslate);
    } catch (err) {
      if (tracked.job_id) {
        trackDownloadJob({
          job_id: tracked.job_id,
          status: 'error',
          message: err instanceof Error ? err.message : 'Erreur téléchargement',
        });
      }
      onNotify('Import error', err instanceof Error ? err.message : 'Failed', 'error');
    } finally {
      setExtExtractStatus(null);
      setBusyChapterUrl(null);
    }
  };

  const handleBatchImportSelected = async () => {
    if (resolvedChapters.length === 0 || selectedChapterUrls.length === 0) return;
    const targets = resolvedChapters.filter((ch) => selectedChapterUrls.includes(ch.url));
    if (targets.length === 0) return;
    setBatchProgress({ cur: 0, tot: targets.length });
    const tracked = await trackDownloadJob({
      series: `${series.title} (${targets.length} ch)`,
      status: 'running',
      current: 0,
      total: targets.length,
      pct: 0,
      message: `Téléchargement 0/${targets.length} chapitres...`,
    });
    let okCount = 0;
    const pipelineLang = toConcretePipelineLang(series.lang);
    for (let i = 0; i < targets.length; i++) {
      const ch = targets[i];
      setBatchProgress({ cur: i + 1, tot: targets.length });
      setBusyChapterUrl(ch.url);
      if (tracked.job_id) {
        trackDownloadJob({
          job_id: tracked.job_id,
          current: i,
          total: targets.length,
          pct: Math.round((i / targets.length) * 100),
          message: `Téléchargement ${i + 1}/${targets.length}: ${ch.title}`,
        });
      }
      try {
        const res = await extractAndImportChapter({
          url: ch.url,
          title: `${series.title} — ${ch.title}`,
          series: series.title,
          chapter: ch.chapter,
          lang: pipelineLang,
          category: selectedCategory || undefined,
          coverUrl: series.cover || undefined,
          extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
          onProgress: (st) => {
            if (st.via === 'extension') {
              setExtExtractStatus({
                title: `${ch.title} (${i + 1}/${targets.length})`,
                progress: st.progress,
                statusText: st.statusText,
                captchaDetected: st.captchaDetected,
              });
            }
          },
        });
        if (res.ok) {
          setImportedChapterUrls((prev) => (prev.includes(ch.url) ? prev : [...prev, ch.url]));
          const canonKey = normalizeCanonicalChapterKey(ch.chapter);
          if (canonKey !== null) {
            setImportedChapterKeys((prev) => (prev.includes(canonKey) ? prev : [...prev, canonKey]));
          }
          await onImportedChapter(res.capture, false);
          okCount += 1;
          if (res.via === 'extension' && i < targets.length - 1) {
            await new Promise((resolve) => setTimeout(resolve, 250));
          }
        }
      } catch {
        // continue with next chapter
      }
    }
    setExtExtractStatus(null);
    setBusyChapterUrl(null);
    setBatchProgress(null);
    setSelectedChapterUrls([]);
    if (tracked.job_id) {
      trackDownloadJob({
        job_id: tracked.job_id,
        status: 'done',
        current: targets.length,
        total: targets.length,
        pct: 100,
        message: `Terminé: ${okCount}/${targets.length} chapitres importés`,
      });
    }
    onNotify(
      'Import multiple terminé',
      `${okCount}/${targets.length} chapitres sauvegardés dans la bibliothèque.`,
      'success'
    );
  };

  const synopsis = sanitizeSynopsis(
    (chaptersData as { synopsis?: string; description?: string } | null)?.synopsis ||
    (chaptersData as { synopsis?: string; description?: string } | null)?.description
  );

  const allVisibleSelected =
    visibleChapters.length > 0 && visibleChapters.every((c) => selectedChapterUrls.includes(c.url));

  return (
    <div
      className="fixed inset-0 z-50 bg-black/70 backdrop-blur-xs flex items-center justify-center p-4"
      onClick={onClose}
    >
      <div
        onClick={(e) => e.stopPropagation()}
        className="w-full max-w-2xl max-h-[85vh] flex flex-col rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden shadow-2xl"
      >
        <div className="px-5 py-4 border-b border-slate-200 dark:border-[#23293a] flex items-center justify-between gap-3">
          <div className="min-w-0">
            <h2 className="text-base font-bold text-slate-900 dark:text-white truncate">
              {cleanSeriesDisplayName(series.title)}
            </h2>
            <p className="text-xs text-slate-500 truncate">{series.author || series.source}</p>
          </div>
          <div className="flex items-center gap-2 shrink-0">
            <button
              type="button"
              onClick={handleRefresh}
              disabled={loadingChapters}
              title="Forcer le rechargement (ignore le cache 6h)"
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#2a3147] text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-50"
            >
              <RefreshCw className={`h-3.5 w-3.5 ${loadingChapters ? 'animate-spin' : ''}`} />
              <span>Actualiser</span>
            </button>
            <button
              type="button"
              onClick={onClose}
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-900 dark:hover:text-white"
            >
              <X className="h-4 w-4" />
            </button>
          </div>
        </div>

        {/* Status strip: Extension version + 6h Cache indicator */}
        <div className="px-5 py-2 border-b border-slate-200 dark:border-[#23293a] bg-slate-50/70 dark:bg-[#0f131f]/70 flex flex-wrap items-center gap-2 text-[11px]">
          {extVersion.installed ? (
            extVersion.isOutdated ? (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-400 font-semibold">
                <AlertTriangle className="h-3 w-3" />
                WebtoonSnap v{extVersion.version || '?'} (Reload requis)
              </span>
            ) : (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-emerald-500/15 text-emerald-600 dark:text-emerald-400 font-semibold">
                <Check className="h-3 w-3" />
                WebtoonSnap v{extVersion.version}
              </span>
            )
          ) : (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-slate-200 dark:bg-[#1f2637] text-slate-500 font-medium">
              Extension absente
            </span>
          )}

          {chaptersData?.cached && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-600 dark:text-sky-400 font-semibold">
              <Database className="h-3 w-3" />
              Cache 6h · {formatCacheAge(chaptersData.cache_age_sec)}
              {chaptersData.cache_source === 'extension' ? ' (Extension)' : ' (Serveur)'}
            </span>
          )}

          {chaptersData && chaptersData.chapters.length > 0 && (
            <span className="ml-auto text-slate-500">
              {visibleChapters.length}/{chaptersData.chapters.length} chapitres
            </span>
          )}

          <label className="inline-flex items-center gap-1.5 ml-auto text-[11px] font-semibold text-slate-600 dark:text-slate-300">
            <span>Catégorie</span>
            <select
              aria-label="Catégorie dataset"
              value={selectedCategory}
              onChange={(e) => setSelectedCategory(normalizeCategoryId(e.target.value))}
              className="px-2 py-1 rounded-md border border-slate-200 dark:border-[#2a3147] bg-white dark:bg-[#131722] text-slate-800 dark:text-slate-100 text-[11px] font-medium"
            >
              <option value="">{UNCATEGORIZED_LABEL}</option>
              {DATASET_CATEGORIES.map((cat) => (
                <option key={cat.id} value={cat.id}>
                  {cat.label}
                </option>
              ))}
            </select>
          </label>
        </div>

        <div className="flex-1 overflow-y-auto p-4 space-y-3">
          {extVersion.isOutdated && (
            <div className="p-3 rounded-xl border border-amber-500/40 bg-amber-500/10 flex flex-wrap items-center justify-between gap-2 text-xs text-amber-800 dark:text-amber-200">
              <div className="flex items-start gap-2 min-w-0">
                <AlertTriangle className="h-4 w-4 shrink-0 mt-0.5 text-amber-500" />
                <p>
                  WebtoonSnap <strong>v{extVersion.version || '?'}</strong> détecté (requis :{' '}
                  <strong>v{REQUIRED_EXTENSION_VERSION}</strong>). Ouvrez{' '}
                  <code className="font-mono-tabular text-[11px]">chrome://extensions</code> et cliquez sur{' '}
                  <strong>« Reload WebtoonSnap »</strong>.
                </p>
              </div>
              <button
                type="button"
                onClick={extVersion.recheck}
                className="px-2.5 py-1 rounded-md bg-amber-500/20 hover:bg-amber-500/30 font-semibold text-[11px] shrink-0"
              >
                Re-vérifier
              </button>
            </div>
          )}

          {extExtractStatus && (
            <div
              className={`p-3 rounded-xl border text-xs flex items-center justify-between gap-3 ${
                extExtractStatus.captchaDetected
                  ? 'border-amber-500/40 bg-amber-500/10 text-amber-800 dark:text-amber-200'
                  : 'border-sky-500/40 bg-sky-500/10 text-sky-800 dark:text-sky-200'
              }`}
            >
              <div className="flex items-center gap-2 min-w-0">
                <Loader2 className="h-3.5 w-3.5 animate-spin shrink-0" />
                <div className="min-w-0">
                  <p className="font-semibold truncate">WebtoonSnap · {extExtractStatus.title}</p>
                  <p className="text-[11px] opacity-85 truncate">{extExtractStatus.statusText}</p>
                </div>
              </div>
              <span className="font-mono-tabular text-[11px] font-bold shrink-0">
                {Math.round(extExtractStatus.progress)}%
              </span>
            </div>
          )}

          {synopsis && (
            <div
              dir="auto"
              className="p-3 rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f] text-xs text-slate-600 dark:text-slate-300 leading-relaxed"
            >
              {synopsis}
            </div>
          )}

          {loadingChapters ? (
            <div className="py-12 flex flex-col items-center justify-center gap-2 text-xs text-slate-500">
              <div className="flex items-center gap-2">
                <Loader2 className="h-4 w-4 animate-spin" />
                <span>Chargement des chapitres...</span>
              </div>
              {extPhase.phase !== 'idle' && extPhase.message && (
                <span
                  className={`text-[11px] text-center max-w-md ${
                    extPhase.phase === 'captcha' || extPhase.captchaDetected
                      ? 'text-amber-500 font-semibold'
                      : 'text-sky-500/90'
                  }`}
                >
                  {extPhase.message}
                </span>
              )}
            </div>
          ) : !chaptersData || chaptersData.chapters.length === 0 ? (
            <div className="py-10 text-center space-y-3">
              {chaptersData?.cloudflare_blocked ? (
                <>
                  <ShieldAlert className="h-7 w-7 text-amber-500 mx-auto" />
                  <p className="text-xs font-semibold text-amber-500">
                    Cloudflare / CAPTCHA détecté sur ce site.
                  </p>
                  <p className="text-[11px] text-slate-500 max-w-sm mx-auto">
                    {extVersion.installed
                      ? 'Validez la vérification dans l’onglet ouvert par WebtoonSnap puis cliquez sur Actualiser.'
                      : 'Installez WebtoonSnap v2.1 pour contourner Cloudflare automatiquement ou ouvrez le site.'}
                  </p>
                  <div className="flex items-center justify-center gap-2">
                    <button
                      type="button"
                      onClick={handleRefresh}
                      className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-amber-500/40 text-amber-600 dark:text-amber-400 hover:bg-amber-500/10 text-xs font-semibold"
                    >
                      <RefreshCw className="h-3.5 w-3.5" />
                      <span>Réessayer</span>
                    </button>
                    {series.url && (
                      <a
                        href={series.url}
                        target="_blank"
                        rel="noreferrer"
                        className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-semibold"
                      >
                        <ExternalLink className="h-3.5 w-3.5" />
                        <span>Ouvrir le site</span>
                      </a>
                    )}
                  </div>
                </>
              ) : (
                <p className="text-xs text-slate-500">Aucun chapitre trouvé.</p>
              )}
            </div>
          ) : (
            <>
              {/* Search, Range selection & Hide already imported controls */}
              <div className="space-y-2 pb-2 border-b border-slate-200 dark:border-[#23293a]">
                <div className="flex flex-wrap items-center gap-2">
                  <div className="relative flex-1 min-w-[180px]">
                    <Search className="h-3.5 w-3.5 text-slate-400 absolute left-2.5 top-1/2 -translate-y-1/2 pointer-events-none" />
                    <input
                      type="text"
                      value={chapterSearch}
                      onChange={(e) => setChapterSearch(e.target.value)}
                      placeholder="Filtrer les chapitres (titre ou n°)..."
                      className="w-full pl-8 pr-7 py-1.5 rounded-lg border border-slate-300 dark:border-[#2a3147] bg-white dark:bg-[#0f131f] text-xs text-slate-800 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/50"
                    />
                    {chapterSearch && (
                      <button
                        type="button"
                        onClick={() => setChapterSearch('')}
                        aria-label="Effacer le filtre"
                        className="absolute right-2 top-1/2 -translate-y-1/2 text-slate-400 hover:text-slate-700 dark:hover:text-white"
                      >
                        <X className="h-3.5 w-3.5" />
                      </button>
                    )}
                  </div>

                  {availableGroups.length > 1 && (
                    <select
                      aria-label="Groupe / Source"
                      value={selectedGroup}
                      onChange={(e) => {
                        setSelectedGroup(e.target.value);
                        setSelectedChapterUrls([]);
                      }}
                      className="px-2.5 py-1.5 rounded-lg border border-slate-300 dark:border-[#2a3147] bg-white dark:bg-[#0f131f] text-[11px] font-semibold text-slate-700 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/50"
                    >
                      <option value="auto">Auto (Meilleur)</option>
                      {availableGroups.map((grp) => (
                        <option key={grp} value={grp}>
                          {grp}
                        </option>
                      ))}
                    </select>
                  )}

                  <button
                    type="button"
                    onClick={() => setHideImported((v) => !v)}
                    className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-[11px] font-semibold border transition-colors ${
                      hideImported
                        ? 'border-emerald-500/50 bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                        : 'border-slate-300 dark:border-[#2a3147] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
                    }`}
                  >
                    <EyeOff className="h-3.5 w-3.5" />
                    <span>Masquer déjà importés ({importedCountInSeries})</span>
                  </button>
                </div>

                {/* Quick range selection */}
                <div className="flex flex-wrap items-center gap-1.5">
                  <span className="text-[11px] text-slate-500 mr-1">Plage rapide :</span>
                  {['1-20', '21-40'].map((preset) => (
                    <button
                      key={preset}
                      type="button"
                      disabled={Boolean(batchProgress)}
                      onClick={() => {
                        setRangeInput(preset);
                        applyRangeSelection(preset);
                      }}
                      className="px-2 py-1 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50"
                    >
                      {preset}
                    </button>
                  ))}
                  <form
                    onSubmit={(e) => {
                      e.preventDefault();
                      applyRangeSelection(rangeInput);
                    }}
                    className="inline-flex items-center gap-1 ml-1"
                  >
                    <input
                      type="text"
                      value={rangeInput}
                      onChange={(e) => setRangeInput(e.target.value)}
                      placeholder="ex: 1-20"
                      className="w-20 px-2 py-1 rounded-md border border-slate-300 dark:border-[#2a3147] bg-white dark:bg-[#0f131f] text-[11px] text-slate-800 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/50"
                    />
                    <button
                      type="submit"
                      disabled={Boolean(batchProgress)}
                      className="px-2 py-1 rounded-md text-[11px] font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50"
                    >
                      OK
                    </button>
                  </form>
                </div>

                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                  <div className="flex items-center gap-2">
                    <button
                      type="button"
                      disabled={Boolean(batchProgress) || visibleChapters.length === 0}
                      onClick={() => {
                        const visUrls = visibleChapters.map((c) => c.url);
                        setSelectedChapterUrls(allVisibleSelected ? [] : visUrls);
                      }}
                      className="px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50"
                    >
                      {allVisibleSelected ? 'Tout désélectionner' : 'Tout sélectionner'}
                    </button>
                    <span className="text-[11px] text-slate-500">
                      {selectedChapterUrls.length} sélectionné(s)
                    </span>
                  </div>
                  <button
                    type="button"
                    disabled={selectedChapterUrls.length === 0 || Boolean(busyChapterUrl) || Boolean(batchProgress)}
                    onClick={handleBatchImportSelected}
                    className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-md text-[11px] font-semibold bg-emerald-600 hover:bg-emerald-500 text-white disabled:opacity-45 transition-colors"
                  >
                    <Download className="h-3.5 w-3.5" />
                    <span>
                      {batchProgress
                        ? `Import ${batchProgress.cur}/${batchProgress.tot}...`
                        : `Importer la sélection (${selectedChapterUrls.length})`}
                    </span>
                  </button>
                </div>
              </div>

              {visibleChapters.length === 0 ? (
                <div className="py-8 text-center text-xs text-slate-500">
                  Aucun chapitre ne correspond aux filtres actuels.
                </div>
              ) : (
                visibleChapters.map((ch) => {
                  const busy = busyChapterUrl === ch.url;
                  const checked = selectedChapterUrls.includes(ch.url);
                  const done = importedMatcher.isImported(ch);
                  const altCount = Array.isArray(ch.alternates) ? ch.alternates.length : 0;
                  const groupLabel = ch.is_official ? 'Official' : (ch.group || '').trim();
                  return (
                    <div
                      key={ch.url}
                      className="flex items-center justify-between gap-3 px-3 py-2.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0f131f]"
                    >
                      <label className="flex items-center gap-2.5 min-w-0 flex-1 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={checked}
                          disabled={Boolean(batchProgress)}
                          onChange={() =>
                            setSelectedChapterUrls((prev) =>
                              prev.includes(ch.url) ? prev.filter((u) => u !== ch.url) : [...prev, ch.url]
                            )
                          }
                          className="h-4 w-4 rounded text-indigo-600 focus:ring-indigo-500 shrink-0"
                        />
                        <span className="text-xs font-medium text-slate-800 dark:text-slate-200 truncate">
                          {cleanChapterDisplayName(ch.title)}
                        </span>
                        {groupLabel && (
                          <span
                            className={`inline-flex items-center px-1.5 py-0.5 rounded text-[10px] font-semibold shrink-0 ${
                              ch.is_official
                                ? 'bg-amber-500/15 text-amber-600 dark:text-amber-400'
                                : 'bg-slate-200/80 dark:bg-[#1e2436] text-slate-600 dark:text-slate-300'
                            }`}
                          >
                            {groupLabel}
                          </span>
                        )}
                        {altCount > 0 && (
                          <span
                            title={`${altCount} autre(s) groupe(s) disponible(s)`}
                            className="inline-flex items-center px-1.5 py-0.5 rounded bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 text-[10px] font-semibold shrink-0"
                          >
                            +{altCount}
                          </span>
                        )}
                        {done && (
                          <span className="inline-flex items-center gap-0.5 px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-500 text-[10px] font-semibold shrink-0">
                            <Check className="h-3 w-3" />
                            Importé
                          </span>
                        )}
                      </label>
                      <div className="flex items-center gap-1.5 shrink-0">
                        <button
                          type="button"
                          disabled={Boolean(busyChapterUrl) || Boolean(batchProgress)}
                          onClick={() => handleImportChapter(ch, false, false)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50"
                        >
                          <Download className="h-3 w-3" />
                          <span>{busy ? '...' : done ? 'Re-sauver' : 'Sauver'}</span>
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(busyChapterUrl) || Boolean(batchProgress)}
                          onClick={() => handleImportChapter(ch, true, false)}
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-indigo-500/40 bg-indigo-500/10 hover:bg-indigo-500/20 text-indigo-600 dark:text-indigo-300 disabled:opacity-50"
                        >
                          <Play className="h-3 w-3 fill-current" />
                          <span>Lire</span>
                        </button>
                        <button
                          type="button"
                          disabled={Boolean(busyChapterUrl) || Boolean(batchProgress)}
                          onClick={() => handleImportChapter(ch, true, true)}
                          title="Importer et traduire en Arabe directement (Turbo)"
                          className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-md text-[11px] font-semibold bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white disabled:opacity-50"
                        >
                          <Sparkles className="h-3 w-3" />
                          <span>Auto AR</span>
                        </button>
                      </div>
                    </div>
                  );
                })
              )}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
