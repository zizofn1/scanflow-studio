import { useEffect, useMemo, useState } from 'react';
import {
  Check,
  Database,
  Download,
  ExternalLink,
  EyeOff,
  Loader2,
  RefreshCw,
  Search,
  ShieldAlert,
  Sparkles,
  X,
} from 'lucide-react';
import type { CaptureSummary, MangaChaptersResponse, SeriesGroup } from '../../types/scanflow';
import { toConcretePipelineLang } from '../../utils/lang';
import { parseChapterNumber } from '../../utils/grouping';
import {
  applyGroupFilter,
  buildImportedChapterMatcher,
  cleanChapterDisplayName,
  extractAvailableGroups,
  normalizeCanonicalChapterKey,
  selectChaptersByRange,
} from '../../utils/chapterHelpers';
import { startPipelineJob } from '../../services/api';
import { useExtensionVersion } from '../../hooks/useExtensionVersion';
import {
  deriveCanonicalSeriesUrl,
  extractAndImportChapter,
  isKnownCloudflareUrl,
  isWebtoonSnapInstalled,
  type ExtChaptersPhase,
} from '../../utils/extensionBridge';

const formatCacheAge = (ageSec?: number): string => {
  if (ageSec === undefined || ageSec < 60) return "à l'instant";
  if (ageSec < 3600) return `il y a ${Math.round(ageSec / 60)} min`;
  const hrs = Math.round((ageSec / 3600) * 10) / 10;
  return `il y a ${hrs} h`;
};

export interface RemoteChaptersProps {
  series: SeriesGroup;
  remoteData: MangaChaptersResponse | null;
  loading: boolean;
  error: string | null;
  extPhase?: ExtChaptersPhase;
  onRetry: () => void;
  onRefresh?: () => void;
  onCaptureImported?: (capture: CaptureSummary) => void;
  onRefreshCaptures?: () => void | Promise<void>;
  onNotify?: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
}

export function RemoteChapters({
  series,
  remoteData,
  loading,
  error,
  extPhase,
  onRetry,
  onRefresh,
  onCaptureImported,
  onRefreshCaptures,
  onNotify,
}: RemoteChaptersProps) {
  const extVersion = useExtensionVersion();
  const [selectedRemoteUrls, setSelectedRemoteUrls] = useState<string[]>([]);
  const [importingRemoteUrl, setImportingRemoteUrl] = useState<string | null>(null);
  const [remoteBatchProg, setRemoteBatchProg] = useState<{ cur: number; tot: number } | null>(null);
  const [sessionImportedUrls, setSessionImportedUrls] = useState<string[]>([]);
  const [sessionImportedKeys, setSessionImportedKeys] = useState<string[]>([]);
  const [chapterSearch, setChapterSearch] = useState('');
  const [selectedGroup, setSelectedGroup] = useState('auto');
  const [rangeInput, setRangeInput] = useState('');
  const [hideImported, setHideImported] = useState(false);
  const [extExtractStatus, setExtExtractStatus] = useState<{
    title: string;
    progress: number;
    statusText: string;
    captchaDetected?: boolean;
  } | null>(null);

  useEffect(() => {
    setSelectedRemoteUrls([]);
    setSessionImportedUrls([]);
    setSessionImportedKeys([]);
    setChapterSearch('');
    setSelectedGroup('auto');
    setRangeInput('');
    setHideImported(false);
  }, [series.id]);

  const importedMatcher = useMemo(
    () =>
      buildImportedChapterMatcher(
        [series],
        series.name,
        sessionImportedUrls,
        sessionImportedKeys
      ),
    [series, sessionImportedUrls, sessionImportedKeys]
  );

  const availableGroups = useMemo(() => {
    if (!remoteData) return [];
    return extractAvailableGroups(remoteData.chapters);
  }, [remoteData]);

  const resolvedChapters = useMemo(() => {
    if (!remoteData) return [];
    return applyGroupFilter(remoteData.chapters, selectedGroup);
  }, [remoteData, selectedGroup]);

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

  const allVisibleSelected =
    visibleChapters.length > 0 && visibleChapters.every((c) => selectedRemoteUrls.includes(c.url));

  const applyRangeSelection = (rawRange: string) => {
    const matched = selectChaptersByRange(visibleChapters, rawRange);
    if (!matched) {
      onNotify?.('Plage invalide', 'Exemple attendu : 1-20, 15 ou 12,15,20-25', 'warning');
      return;
    }
    setSelectedRemoteUrls(matched);
    if (matched.length === 0) {
      onNotify?.('Aucun chapitre', `Aucun chapitre visible dans la plage « ${rawRange.trim()} ».`, 'info');
    }
  };

  const rawSeriesUrl = series.chapters.find((c) => c.url)?.url || series.sourceUrl || '';
  const canonicalSeriesUrl =
    remoteData?.series_url || deriveCanonicalSeriesUrl(rawSeriesUrl) || rawSeriesUrl;
  const isBlocked =
    Boolean(remoteData?.cloudflare_blocked) ||
    (!loading &&
      !error &&
      (!remoteData || remoteData.chapters.length === 0) &&
      isKnownCloudflareUrl(canonicalSeriesUrl));

  const markImported = (url: string, chapter: string) => {
    setSessionImportedUrls((prev) => (prev.includes(url) ? prev : [...prev, url]));
    const canonKey = normalizeCanonicalChapterKey(chapter);
    if (canonKey !== null) {
      setSessionImportedKeys((prev) => (prev.includes(canonKey) ? prev : [...prev, canonKey]));
    }
  };

  const handleRefreshClick = () => {
    if (loading) return;
    if (onRefresh) onRefresh();
    else onRetry();
  };

  return (
    <div className="p-4 space-y-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2 text-[11px]">
          {remoteData?.cached && (
            <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-sky-500/15 text-sky-600 dark:text-sky-400 font-semibold">
              <Database className="h-3 w-3" />
              Cache 6h · {formatCacheAge(remoteData.cache_age_sec)}
              {remoteData.cache_source === 'extension' ? ' (Extension)' : ' (Serveur)'}
            </span>
          )}
          {remoteData && remoteData.chapters.length > 0 && (
            <span className="text-slate-500">
              {visibleChapters.length}/{remoteData.chapters.length} chapitres
            </span>
          )}
        </div>
        <button
          type="button"
          onClick={handleRefreshClick}
          disabled={loading}
          title="Forcer le rechargement (ignore le cache 6h)"
          className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#2a3147] text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-50"
        >
          <RefreshCw className={`h-3.5 w-3.5 ${loading ? 'animate-spin' : ''}`} />
          <span>Actualiser</span>
        </button>
      </div>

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
      {loading ? (
        <div className="py-12 flex flex-col items-center justify-center gap-2 text-xs text-slate-500">
          <div className="flex items-center gap-2">
            <Loader2 className="h-4 w-4 animate-spin" />
            <span>Chargement des chapitres depuis le site original...</span>
          </div>
          {extPhase && extPhase.phase !== 'idle' && extPhase.message && (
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
      ) : error ? (
        <div className="py-8 text-center space-y-2">
          <p className="text-xs text-rose-400">{error}</p>
          <button
            type="button"
            onClick={onRetry}
            className="px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600 text-white"
          >
            Réessayer
          </button>
        </div>
      ) : !remoteData || remoteData.chapters.length === 0 ? (
        isBlocked ? (
          <div className="py-10 text-center space-y-3">
            <ShieldAlert className="h-7 w-7 text-amber-500 mx-auto" />
            <p className="text-xs font-semibold text-amber-500">
              Cloudflare / CAPTCHA détecté sur ce site.
            </p>
            <p className="text-[11px] text-slate-500 max-w-sm mx-auto">
              {extVersion.installed || isWebtoonSnapInstalled()
                ? 'Validez la vérification dans l’onglet ouvert par WebtoonSnap puis cliquez sur Actualiser.'
                : 'Installez WebtoonSnap v2.1 pour contourner Cloudflare automatiquement ou ouvrez le site.'}
            </p>
            {remoteData?.error && (
              <p className="text-[11px] text-slate-400 max-w-sm mx-auto">{remoteData.error}</p>
            )}
            <div className="flex items-center justify-center gap-2">
              <button
                type="button"
                onClick={handleRefreshClick}
                className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg border border-amber-500/40 text-amber-600 dark:text-amber-400 hover:bg-amber-500/10 text-xs font-semibold"
              >
                <RefreshCw className="h-3.5 w-3.5" />
                <span>Réessayer</span>
              </button>
              {canonicalSeriesUrl && (
                <a
                  href={canonicalSeriesUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 px-3.5 py-2 rounded-lg bg-amber-600 hover:bg-amber-500 text-white text-xs font-semibold"
                >
                  <ExternalLink className="h-3.5 w-3.5" />
                  <span>Ouvrir le site</span>
                </a>
              )}
            </div>
          </div>
        ) : (
          <p className="py-10 text-center text-xs text-slate-500">Aucun chapitre trouvé sur le site original.</p>
        )
      ) : (
        <>
          {/* Search, Group filter, Hide already imported & Quick range selection */}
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
                    setSelectedRemoteUrls([]);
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
                  disabled={Boolean(remoteBatchProg)}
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
                  className="w-24 px-2 py-1 rounded-md border border-slate-300 dark:border-[#2a3147] bg-white dark:bg-[#0f131f] text-[11px] text-slate-800 dark:text-slate-100 placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-indigo-500/50"
                />
                <button
                  type="submit"
                  disabled={Boolean(remoteBatchProg)}
                  className="px-2 py-1 rounded-md text-[11px] font-semibold bg-indigo-600 hover:bg-indigo-500 text-white disabled:opacity-50"
                >
                  OK
                </button>
              </form>
              {selectedRemoteUrls.length > 0 && (
                <button
                  type="button"
                  disabled={Boolean(remoteBatchProg)}
                  onClick={() => {
                    setSelectedRemoteUrls([]);
                    setRangeInput('');
                  }}
                  className="px-2 py-1 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-600 dark:text-slate-300 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50"
                >
                  Effacer
                </button>
              )}
            </div>

            <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  disabled={Boolean(remoteBatchProg) || visibleChapters.length === 0}
                  onClick={() => {
                    const visUrls = visibleChapters.map((c) => c.url);
                    setSelectedRemoteUrls(allVisibleSelected ? [] : visUrls);
                  }}
                  className="px-2.5 py-1.5 rounded-md text-[11px] font-semibold border border-slate-300 dark:border-[#2a3147] text-slate-700 dark:text-slate-200 hover:bg-slate-200/60 dark:hover:bg-[#1a2030] disabled:opacity-50"
                >
                  {allVisibleSelected ? 'Tout désélectionner' : 'Tout sélectionner'}
                </button>
                <span className="text-[11px] text-slate-500">{selectedRemoteUrls.length} sélectionné(s)</span>
              </div>
              <div className="flex flex-wrap items-center gap-2">
                <button
                  type="button"
                  disabled={selectedRemoteUrls.length === 0 || Boolean(importingRemoteUrl) || Boolean(remoteBatchProg)}
                  onClick={async () => {
                    const targets = [...resolvedChapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                      (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                    );
                    setRemoteBatchProg({ cur: 0, tot: targets.length });
                    let importedCount = 0;
                    let failedCount = 0;
                    const lang = toConcretePipelineLang(series.lang);
                    for (let i = 0; i < targets.length; i++) {
                      const ch = targets[i];
                      setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                      setImportingRemoteUrl(ch.url);
                      try {
                        const res = await extractAndImportChapter({
                          url: ch.url,
                          title: `${series.name} — ${ch.title}`,
                          series: series.name,
                          chapter: ch.chapter,
                          lang,
                          coverUrl: series.coverUrl || undefined,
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
                          importedCount += 1;
                          markImported(ch.url, ch.chapter);
                          if (res.capture) onCaptureImported?.(res.capture);
                          if (res.via === 'extension' && i < targets.length - 1) {
                            await new Promise((resolve) => setTimeout(resolve, 250));
                          }
                        } else {
                          failedCount += 1;
                        }
                      } catch {
                        failedCount += 1;
                      }
                    }
                    setExtExtractStatus(null);
                    if (importedCount > 0) {
                      await onRefreshCaptures?.();
                    }
                    if (failedCount > 0) {
                      onNotify?.(
                        'Import partiel',
                        `${importedCount} importé(s), ${failedCount} échec(s) (Cloudflare ou 0 image).`,
                        importedCount > 0 ? 'warning' : 'error'
                      );
                    } else if (importedCount > 0) {
                      onNotify?.('Import terminé', `${importedCount} chapitre(s) importé(s).`, 'success');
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
                    const targets = [...resolvedChapters.filter((c) => selectedRemoteUrls.includes(c.url))].sort(
                      (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                    );
                    const lang = toConcretePipelineLang(series.lang);
                    setRemoteBatchProg({ cur: 0, tot: targets.length });
                    let importedCount = 0;
                    let failedCount = 0;
                    for (let i = 0; i < targets.length; i++) {
                      const ch = targets[i];
                      setRemoteBatchProg({ cur: i + 1, tot: targets.length });
                      setImportingRemoteUrl(ch.url);
                      try {
                        const res = await extractAndImportChapter({
                          url: ch.url,
                          title: `${series.name} — ${ch.title}`,
                          series: series.name,
                          chapter: ch.chapter,
                          lang,
                          coverUrl: series.coverUrl || undefined,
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
                          importedCount += 1;
                          markImported(ch.url, ch.chapter);
                          if (res.capture) onCaptureImported?.(res.capture);
                          if (
                            (res.failedCount ?? 0) > 0 ||
                            (res.imagesIntegrity && !res.imagesIntegrity.complete)
                          ) {
                            onNotify?.(
                              'Import incomplet',
                              `${ch.title}: ${res.imageCount}/${res.requestedCount ?? res.imageCount} images (${res.failedCount ?? 0} échouées${res.imagesIntegrity?.corrupt ? `, ${res.imagesIntegrity.corrupt} corrompues` : ''})`,
                              'warning'
                            );
                          }
                          if (res.folder) {
                            await startPipelineJob({
                              folder: res.folder,
                              lang,
                              series: series.name,
                              auto_stitch: true,
                              run_ocr: true,
                              run_translate: true,
                              run_typeset: true,
                              stream_pages: true,
                              ctx_window: 1,
                            });
                          }
                          if (res.via === 'extension' && i < targets.length - 1) {
                            await new Promise((resolve) => setTimeout(resolve, 250));
                          }
                        } else {
                          failedCount += 1;
                        }
                      } catch {
                        failedCount += 1;
                      }
                    }
                    setExtExtractStatus(null);
                    if (importedCount > 0) {
                      await onRefreshCaptures?.();
                    }
                    if (failedCount > 0) {
                      onNotify?.(
                        'Import & Auto All partiel',
                        `${importedCount} lancé(s), ${failedCount} échec(s).`,
                        importedCount > 0 ? 'warning' : 'error'
                      );
                    } else if (importedCount > 0) {
                      onNotify?.('Import & Auto All lancés', `${importedCount} chapitre(s) en file.`, 'success');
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
            </div>
          </div>
          {visibleChapters.length === 0 ? (
            <div className="py-8 text-center text-xs text-slate-500">
              Aucun chapitre ne correspond aux filtres actuels.
            </div>
          ) : (
            <div className="max-h-[520px] overflow-y-auto space-y-2 pr-1">
              {visibleChapters.map((ch) => {
                const alreadyLocal = importedMatcher.isImported(ch);
                const checked = selectedRemoteUrls.includes(ch.url);
                const busy = importingRemoteUrl === ch.url;
                const altCount = Array.isArray(ch.alternates) ? ch.alternates.length : 0;
                const groupLabel = ch.is_official ? 'Official' : (ch.group || '').trim();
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
                          const res = await extractAndImportChapter({
                            url: ch.url,
                            title: `${series.name} — ${ch.title}`,
                            series: series.name,
                            chapter: ch.chapter,
                            lang: toConcretePipelineLang(series.lang),
                            coverUrl: series.coverUrl || undefined,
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
                            },
                          });
                          if (res.ok) {
                            markImported(ch.url, ch.chapter);
                            if (res.capture) onCaptureImported?.(res.capture);
                            void onRefreshCaptures?.();
                            if (
                              (res.failedCount ?? 0) > 0 ||
                              (res.imagesIntegrity && !res.imagesIntegrity.complete)
                            ) {
                              onNotify?.(
                                'Import incomplet',
                                `${ch.title}: ${res.imageCount}/${res.requestedCount ?? res.imageCount} images téléchargées (${res.failedCount ?? 0} échouées${res.imagesIntegrity?.corrupt ? `, ${res.imagesIntegrity.corrupt} corrompues` : ''})`,
                                'warning'
                              );
                            } else {
                              onNotify?.(
                                'Chapitre importé',
                                `${ch.title}${res.via === 'extension' ? ' (via WebtoonSnap)' : ''}`,
                                'success'
                              );
                            }
                          } else {
                            onNotify?.(
                              res.blocked ? 'Extraction bloquée' : 'WebtoonSnap',
                              res.error,
                              'warning'
                            );
                          }
                        } catch (err) {
                          onNotify?.(
                            'Erreur import',
                            err instanceof Error ? err.message : `Échec pour ${ch.title}.`,
                            'error'
                          );
                        } finally {
                          setExtExtractStatus(null);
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
          )}
        </>
      )}
    </div>
  );
}
