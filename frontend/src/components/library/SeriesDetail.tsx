import { useCallback, useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  Check,
  CloudUpload,
  Database,
  Download,
  ExternalLink,
  Globe,
  Heart,
  ImagePlus,
  Layers,
  Play,
  Sparkles,
  Trash2,
  Wrench,
  Zap,
} from 'lucide-react';
import type {
  CaptureSummary,
  GlossaryMode,
  MangaChaptersResponse,
  OpenChapterOptions,
  SeriesFlaggedResponse,
  SeriesGroup,
  StudioViewMode,
} from '../../types/scanflow';
import { formatChapterLabel, parseChapterNumber } from '../../utils/grouping';
import {
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
  formatShortChapterBadge,
} from '../../utils/chapterHelpers';
import { CoverImage } from '../CoverImage';
import {
  fetchSeriesCover,
  fetchSeriesFlagged,
  getChapterExportUrl,
  getSeriesExportUrl,
  resetCapturePipeline,
  startPipelineJob,
  startSeriesGlossaryJob,
  subscribeToPipelineJob,
  syncCaptureToDrive,
  updateChapterCategory,
  updateSeriesCategory,
} from '../../services/api';
import {
  DATASET_CATEGORIES,
  getCategoryLabel,
  normalizeCategoryId,
  UNCATEGORIZED_LABEL,
} from '../../utils/categories';
import { useExtensionVersion } from '../../hooks/useExtensionVersion';
import {
  fetchRemoteChaptersWithFallback,
  isWebtoonSnapInstalled,
  reimportChapterImagesWithFallback,
  type ExtChaptersPhase,
} from '../../utils/extensionBridge';
import { toConcretePipelineLang } from '../../utils/lang';
import { readStoredGlossaryMode, writeStoredGlossaryMode } from '../../services/pipeline';
import {
  decideAutoAllAction,
  inspectChapterForAutoAll,
  type AutoAllPreflightInfo,
} from '../../utils/pipelinePreflight';
import { ConfirmDialog } from '../ConfirmDialog';
import { RemoteChapters } from './RemoteChapters';

export const SERIES_TAGS = ['En cours', 'Préféré', 'Terminé', 'À lire', 'En pause'] as const;

export interface SeriesDetailProps {
  series: SeriesGroup;
  synopsis?: string;
  isFavorite: boolean;
  seriesTag: string;
  readChapters?: Set<string>;
  onBack: () => void;
  onToggleFavorite: (series: SeriesGroup) => void;
  onSetSeriesTag: (seriesId: string, tag: string) => void;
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
  onUnmarkChapterRead?: (folder: string) => void;
  onCaptureImported?: (capture: CaptureSummary) => void;
  onRefreshCaptures?: () => void | Promise<void>;
  onRemoveFromLibrary?: (series: SeriesGroup) => Promise<void> | void;
  onNotify?: (
    title: string,
    description: string,
    variant?: 'info' | 'success' | 'warning' | 'error'
  ) => void;
}

export function SeriesDetail({
  series,
  synopsis,
  isFavorite,
  seriesTag,
  readChapters,
  onBack,
  onToggleFavorite,
  onSetSeriesTag,
  onOpenChapter,
  onDeleteChapter,
  onAddToDataset,
  onBatchOcr,
  onSeriesAutoAll,
  onOpenJobs,
  onUnmarkChapterRead,
  onCaptureImported,
  onRefreshCaptures,
  onRemoveFromLibrary,
  onNotify,
}: SeriesDetailProps) {
  const extVersion = useExtensionVersion();
  const [checkedFolders, setCheckedFolders] = useState<string[]>([]);
  const [chapterSortAsc, setChapterSortAsc] = useState<boolean>(false);
  const [seriesGlossaryMode, setSeriesGlossaryMode] = useState<GlossaryMode>(() => readStoredGlossaryMode());
  const [batchBusy, setBatchBusy] = useState(false);
  const [coverBusy, setCoverBusy] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const exportMenuRef = useRef<HTMLDivElement | null>(null);
  const [confirmingRemove, setConfirmingRemove] = useState(false);
  const [removeBusy, setRemoveBusy] = useState(false);
  const [confirmDeleteFolder, setConfirmDeleteFolder] = useState<string | null>(null);
  const [confirmRepairChapter, setConfirmRepairChapter] = useState<CaptureSummary | null>(null);
  const [confirmSeriesGlossary, setConfirmSeriesGlossary] = useState(false);
  const [seriesGlossaryBusy, setSeriesGlossaryBusy] = useState(false);
  const [repairBusyFolder, setRepairBusyFolder] = useState<string | null>(null);
  const [autoAllChapter, setAutoAllChapter] = useState<{
    chapter: CaptureSummary;
    preflight: AutoAllPreflightInfo;
  } | null>(null);
  const [autoAllResetBusy, setAutoAllResetBusy] = useState(false);
  const repairUnsubRef = useRef<(() => void) | null>(null);
  const [driveSyncFolder, setDriveSyncFolder] = useState<string | null>(null);
  const [driveMsg, setDriveMsg] = useState<Record<string, string>>({});
  const [flaggedInfo, setFlaggedInfo] = useState<SeriesFlaggedResponse | null>(null);
  const [categoryBusy, setCategoryBusy] = useState(false);
  const [chapterCategoryBusy, setChapterCategoryBusy] = useState<string | null>(null);
  const [detailTab, setDetailTab] = useState<'local' | 'remote'>(
    series.chapters.length === 0 ? 'remote' : 'local'
  );
  const [remoteData, setRemoteData] = useState<MangaChaptersResponse | null>(null);
  const [loadingRemote, setLoadingRemote] = useState(false);
  const [remoteError, setRemoteError] = useState<string | null>(null);
  const [remoteExtPhase, setRemoteExtPhase] = useState<ExtChaptersPhase>({ phase: 'idle', message: '' });
  const remoteAbortRef = useRef<AbortController | null>(null);

  useEffect(() => {
    return () => {
      remoteAbortRef.current?.abort();
      repairUnsubRef.current?.();
    };
  }, []);

  const handleConfirmRepairChapter = async () => {
    const target = confirmRepairChapter;
    setConfirmRepairChapter(null);
    if (!target || !target.url) return;
    setRepairBusyFolder(target.folder);
    try {
      const lang = toConcretePipelineLang(target.lang || series.lang);
      const res = await reimportChapterImagesWithFallback({
        folder: target.folder,
        chapterUrl: target.url,
        title: target.title,
        series: target.series || series.name,
        chapter: target.chapter,
        lang,
        coverUrl: target.cover_url || series.coverUrl || undefined,
        extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
      });
      if (!res.ok) {
        onNotify?.('Échec de la réparation', res.error, res.blocked ? 'warning' : 'error');
        return;
      }
      await onRefreshCaptures?.();
      const gm = readStoredGlossaryMode();
      const req = {
        folder: target.folder,
        lang,
        series: target.series || series.name,
        auto_stitch: true,
        run_ocr: true,
        run_translate: true,
        run_typeset: true,
        stream_pages: true,
        ctx_window: 1,
        repair_from_prev: true,
        auto_glossary: gm !== 'off',
        glossary_mode: gm,
      };
      const started = await startPipelineJob(req);
      onNotify?.(
        'Réparation lancée',
        `${res.savedCount}/${res.requestedCount} images téléchargées — réutilisation des traductions & OCR en cours…`,
        'info'
      );
      repairUnsubRef.current?.();
      repairUnsubRef.current = subscribeToPipelineJob(
        started.job_id,
        req,
        (event) => {
          if (event.status === 'done') {
            repairUnsubRef.current = null;
            if (event.repair_stats) {
              const rs = event.repair_stats;
              onNotify?.(
                'Réparation terminée',
                `Réparé : ${rs.reused_count} réutilisées, ${rs.newly_translated_needed} nouvelles traduites, ${rs.recovered_ocr_count} récupérées par OCR`,
                'success'
              );
            } else {
              onNotify?.('Réparation terminée', event.message, 'success');
            }
            void onRefreshCaptures?.();
          } else if (event.status === 'error') {
            repairUnsubRef.current = null;
            onNotify?.('Erreur réparation', event.error || event.message, 'error');
          } else if (event.status === 'cancelled') {
            repairUnsubRef.current = null;
          }
        },
        (errMsg) => {
          repairUnsubRef.current = null;
          onNotify?.('Stream error', errMsg, 'error');
        }
      );
    } catch (err) {
      onNotify?.(
        'Erreur réparation',
        err instanceof Error ? err.message : 'Erreur lors de la réparation du chapitre.',
        'error'
      );
    } finally {
      setRepairBusyFolder(null);
    }
  };

  const chapterFoldersKey = series.chapters.map((c) => c.folder).join(',');

  useEffect(() => {
    if (!chapterFoldersKey) {
      setFlaggedInfo(null);
      return;
    }
    const controller = new AbortController();
    fetchSeriesFlagged(chapterFoldersKey.split(','), controller.signal)
      .then((res) => {
        if (!controller.signal.aborted) {
          setFlaggedInfo(res);
        }
      })
      .catch(() => {
        // Non-critical QA badge fetch
      });
    return () => controller.abort();
  }, [chapterFoldersKey]);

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

  const toggleFolderCheck = (folder: string) => {
    setCheckedFolders((prev) =>
      prev.includes(folder) ? prev.filter((f) => f !== folder) : [...prev, folder]
    );
  };

  const handleBatchOcrClick = async () => {
    const baseChapters =
      checkedFolders.length > 0
        ? series.chapters.filter((c) => checkedFolders.includes(c.folder))
        : series.chapters;
    // Sort ascending: lowest chapter number first (Ch. 1 -> Ch. 2 -> ...)
    const targets = [...baseChapters]
      .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title))
      .map((c) => c.folder);
    setBatchBusy(true);
    try {
      await onBatchOcr(targets);
      setCheckedFolders([]);
    } catch (err) {
      onNotify?.(
        'Erreur Batch OCR',
        err instanceof Error ? err.message : 'Échec du traitement Batch OCR.',
        'error'
      );
    } finally {
      setBatchBusy(false);
    }
  };

  const loadRemoteChapters = useCallback(async (refresh = false) => {
    remoteAbortRef.current?.abort();
    const controller = new AbortController();
    remoteAbortRef.current = controller;
    setLoadingRemote(true);
    setRemoteError(null);
    setRemoteExtPhase({ phase: 'idle', message: '' });
    try {
      const sampleUrl = series.chapters.find((c) => c.url)?.url || series.sourceUrl || '';
      const data = await fetchRemoteChaptersWithFallback({
        seriesName: series.name,
        rawUrl: sampleUrl,
        refresh,
        extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
        signal: controller.signal,
        onStatus: (st) => {
          if (!controller.signal.aborted) {
            setRemoteExtPhase(st);
          }
        },
      });
      if (!controller.signal.aborted) {
        setRemoteData(data);
      }
    } catch (err) {
      if (!controller.signal.aborted) {
        setRemoteError(err instanceof Error ? err.message : 'Erreur lors du chargement du site original');
      }
    } finally {
      if (!controller.signal.aborted) {
        setLoadingRemote(false);
        setRemoteExtPhase({ phase: 'idle', message: '' });
      }
    }
  }, [extVersion.installed, series.chapters, series.name, series.sourceUrl]);

  useEffect(() => {
    if (series.chapters.length === 0 && !remoteData && !loadingRemote && !remoteError) {
      void loadRemoteChapters();
    }
  }, [series.chapters.length, remoteData, loadingRemote, remoteError, loadRemoteChapters]);

  useEffect(() => {
    if (!exportOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (exportMenuRef.current && !exportMenuRef.current.contains(e.target as Node)) {
        setExportOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') setExportOpen(false);
    };
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [exportOpen]);

  const allSelected =
    series.chapters.length > 0 &&
    series.chapters.every((c) => checkedFolders.includes(c.folder));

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
            onBack();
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
            src={series.coverUrl}
            alt=""
            className="w-full h-full object-cover opacity-20 dark:opacity-25 blur-2xl scale-110"
          />
          <div className="absolute inset-0 bg-gradient-to-r from-white/95 via-white/85 to-white/60 dark:from-[#0b0d14]/95 dark:via-[#131722]/85 dark:to-[#131722]/60" />
        </div>

        <div className="relative flex flex-col sm:flex-row gap-6 p-6 items-start sm:items-end">
          <div className="group/cover relative w-32 sm:w-40 aspect-[2/3] rounded-lg overflow-hidden border border-slate-200/80 dark:border-[#2a3146] shadow-xl shrink-0">
            <CoverImage
              src={series.coverUrl}
              alt={series.name}
              fallbackTitle={series.name}
              className="w-full h-full object-cover"
            />
            <button
              type="button"
              disabled={coverBusy}
              onClick={async () => {
                setCoverBusy(true);
                try {
                  const res = await fetchSeriesCover(
                    series.name,
                    series.chapters.map((c) => c.folder)
                  );
                  await onRefreshCaptures?.();
                  onNotify?.(
                    'Couverture HD mise à jour',
                    res.matched_title ? `Source : ${res.matched_title}` : 'Nouvelle couverture enregistrée.',
                    'success'
                  );
                } catch (err) {
                  onNotify?.(
                    'Cover HD introuvable',
                    err instanceof Error ? err.message : 'Impossible de récupérer une couverture HD.',
                    'error'
                  );
                } finally {
                  setCoverBusy(false);
                }
              }}
              title="Chercher une couverture HD en ligne pour cette série"
              className="absolute bottom-2 inset-x-2 inline-flex items-center justify-center gap-1 px-2 py-1.5 rounded-md bg-black/75 hover:bg-indigo-600 text-white text-[11px] font-semibold opacity-100 sm:opacity-0 sm:group-hover/cover:opacity-100 focus:opacity-100 transition-all backdrop-blur-xs disabled:opacity-60"
            >
              <ImagePlus className="h-3 w-3" aria-hidden="true" />
              <span>{coverBusy ? 'Recherche...' : 'Cover HD'}</span>
            </button>
          </div>

          <div className="space-y-3 min-w-0 flex-1">
            <div className="flex flex-wrap items-center gap-2 text-xs font-medium text-slate-600 dark:text-slate-400">
              <span className="font-mono-tabular font-semibold text-indigo-600 dark:text-indigo-400">
                {series.lang}
              </span>
              <span aria-hidden="true">·</span>
              <span className="tabular-nums">{series.totalChapters} Chapters</span>
              <span aria-hidden="true">·</span>
              <span className="tabular-nums">{series.translatedCount} Translated (AR)</span>
              <span aria-hidden="true">·</span>
              <span className="tabular-nums">{series.inDatasetCount} in Dataset</span>
              {flaggedInfo && flaggedInfo.total_flagged > 0 && (
                <>
                  <span aria-hidden="true">·</span>
                  <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded-full bg-amber-500/15 text-amber-600 dark:text-amber-300 font-semibold tabular-nums">
                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                    <span>{flaggedInfo.total_flagged} à revoir</span>
                  </span>
                </>
              )}
            </div>

            <h1 className="text-2xl sm:text-3xl font-bold tracking-tight text-slate-900 dark:text-white text-balance">
              {cleanSeriesDisplayName(series.name)}
            </h1>

            {synopsis && (
              <p
                dir="auto"
                className="text-xs sm:text-sm text-slate-600 dark:text-slate-300 leading-relaxed max-w-3xl bg-slate-100/70 dark:bg-[#0f131f]/75 border border-slate-200/70 dark:border-[#23293a] rounded-xl px-3.5 py-2.5"
              >
                {synopsis}
              </p>
            )}

            <div className="flex flex-wrap items-center gap-2.5 pt-1">
              {series.chapters.length > 0 && (() => {
                const asc = [...series.chapters].sort(
                  (a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title)
                );
                const nextUnread = asc.find((c) => !readChapters?.has(c.folder)) || series.chapters[0];
                const pending = asc.filter((c) => !c.has_typeset);
                const targets = pending.length > 0 ? pending : asc;
                const firstTarget = targets[0];
                const hasPartial = asc.some((c) => (c.has_ocr || c.has_translation) && !c.has_typeset);
                const eligibleGlossaryChapters = asc.filter(
                  (c) =>
                    c.has_ocr ||
                    c.has_translation ||
                    (c.translated_pages_count ?? 0) > 0 ||
                    (c.pipeline_state && c.pipeline_state !== 'clean')
                );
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
                            series.name,
                            true,
                            seriesGlossaryMode
                          );
                        } else {
                          onOpenChapter(firstTarget, true);
                        }
                      }}
                      title="Traduire automatiquement en Arabe (reprend sans refaire les pages déjà prêtes)"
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

                    <select
                      aria-label="Mode Glossaire Série"
                      value={seriesGlossaryMode}
                      onChange={(e) => {
                        const nextMode = e.target.value as GlossaryMode;
                        setSeriesGlossaryMode(nextMode);
                        writeStoredGlossaryMode(nextMode);
                      }}
                      title="Auto-Glossaire (GLiNER NER + traduction Hy-MT3-7B auto puis retour 1.8B). Laissez sur Off si le glossaire de la série est déjà prêt."
                      className="px-2.5 py-2 rounded-lg border border-indigo-500/30 bg-indigo-500/5 text-indigo-700 dark:text-indigo-300 text-xs font-medium"
                    >
                      <option value="off">Glossaire: Off</option>
                      <option value="after">Glossaire: Après (Streaming ⚡)</option>
                      <option value="before">Glossaire: Avant (Batch)</option>
                    </select>

                    <button
                      type="button"
                      disabled={eligibleGlossaryChapters.length === 0 || seriesGlossaryBusy}
                      onClick={() => setConfirmSeriesGlossary(true)}
                      title="Générer/mettre à jour le glossaire sur toute la série (GLiNER NER + traduction Hy-MT3-7B, sans relancer OCR/traduction)"
                      className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-lg border border-amber-500/40 bg-amber-500/10 hover:bg-amber-500/20 text-amber-700 dark:text-amber-300 text-xs font-semibold transition-colors whitespace-nowrap disabled:opacity-50"
                    >
                      <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
                      <span>Auto-Glossaire (Série)</span>
                    </button>

                    <div ref={exportMenuRef} className="relative">
                      <button
                        type="button"
                        onClick={() => setExportOpen((o) => !o)}
                        aria-expanded={exportOpen}
                        className="inline-flex items-center gap-1.5 px-3.5 py-2.5 rounded-lg border border-indigo-500/30 bg-indigo-500/10 hover:bg-indigo-500/20 text-indigo-600 dark:text-indigo-300 text-xs font-semibold transition-colors whitespace-nowrap"
                      >
                        <Download className="h-3.5 w-3.5" />
                        <span>Export Série</span>
                      </button>

                      {exportOpen && (
                        <div className="absolute left-0 mt-1.5 w-52 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#151a27] shadow-xl py-1.5 z-30">
                          {(
                            [
                              { fmt: 'cbz', label: 'Export CBZ (Mihon)' },
                              { fmt: 'pdf', label: 'Export PDF (.pdf)' },
                              { fmt: 'zip', label: 'Export ZIP (.zip)' },
                            ] as const
                          ).map(({ fmt, label }) => (
                            <a
                              key={fmt}
                              href={getSeriesExportUrl({
                                folders: asc.map((c) => c.folder),
                                series: series.name,
                                format: fmt,
                                mode: 'translated',
                                order: 'asc',
                              })}
                              onClick={() => setExportOpen(false)}
                              className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                            >
                              <Download className="h-3.5 w-3.5 text-indigo-500" />
                              <span>{label}</span>
                            </a>
                          ))}
                        </div>
                      )}
                    </div>
                  </>
                );
              })()}

              <button
                type="button"
                onClick={() => onToggleFavorite(series)}
                title={isFavorite ? 'Retirer des favoris' : 'Suivre (badge NEW sur nouveau chapitre)'}
                className={`inline-flex items-center gap-1.5 px-3 py-2.5 rounded-lg border text-xs font-semibold transition-colors ${
                  isFavorite
                    ? 'border-rose-500/50 bg-rose-500/15 text-rose-400'
                    : 'border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 text-slate-600 dark:text-slate-300'
                }`}
              >
                <Heart className={`h-3.5 w-3.5 ${isFavorite ? 'fill-rose-500 text-rose-500' : ''}`} />
                <span>{isFavorite ? 'Suivi ♥' : 'Suivre'}</span>
              </button>

              <select
                aria-label="Tag de lecture"
                value={seriesTag}
                onChange={(e) => onSetSeriesTag(series.id, e.target.value)}
                className="px-3 py-2.5 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 text-slate-800 dark:text-slate-100 text-xs font-semibold"
              >
                <option value="">Tag: Aucun</option>
                {SERIES_TAGS.map((t) => (
                  <option key={t} value={t}>
                    {t}
                  </option>
                ))}
              </select>

              <select
                aria-label="Catégorie dataset de la série"
                disabled={categoryBusy}
                value={normalizeCategoryId(series.category)}
                onChange={async (e) => {
                  const nextCat = normalizeCategoryId(e.target.value);
                  setCategoryBusy(true);
                  try {
                    const res = await updateSeriesCategory(series.name, nextCat, true);
                    await onRefreshCaptures?.();
                    onNotify?.(
                      'Catégorie mise à jour',
                      `${getCategoryLabel(nextCat)} appliqué à "${series.name}" (${res.updated_chapters} ch).`,
                      'success'
                    );
                  } catch (err) {
                    onNotify?.(
                      'Erreur catégorie',
                      err instanceof Error ? err.message : 'Impossible de mettre à jour la catégorie.',
                      'error'
                    );
                  } finally {
                    setCategoryBusy(false);
                  }
                }}
                className="px-3 py-2.5 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 text-slate-800 dark:text-slate-100 text-xs font-semibold disabled:opacity-50"
              >
                <option value="">Catégorie: {UNCATEGORIZED_LABEL}</option>
                {DATASET_CATEGORIES.map((cat) => (
                  <option key={cat.id} value={cat.id}>
                    {cat.label}
                  </option>
                ))}
              </select>

              {series.sourceUrl && (
                <a
                  href={series.sourceUrl}
                  target="_blank"
                  rel="noreferrer"
                  className="inline-flex items-center gap-1.5 px-3 py-2.5 rounded-lg border border-slate-300 dark:border-[#2a3146] bg-white/80 dark:bg-[#1a2030]/80 hover:border-indigo-500/50 text-slate-700 dark:text-slate-200 text-xs font-semibold transition-colors whitespace-nowrap"
                >
                  <ExternalLink className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>Source</span>
                </a>
              )}

              {series.chapters.length === 0 && series.isPersisted && onRemoveFromLibrary && (
                confirmingRemove ? (
                  <div className="inline-flex items-center gap-1.5 px-2 py-1.5 rounded-lg border border-rose-500/50 bg-rose-500/10">
                    <span className="text-[11px] font-semibold text-rose-500 dark:text-rose-300 px-1">
                      Confirmer ?
                    </span>
                    <button
                      type="button"
                      disabled={removeBusy}
                      onClick={async () => {
                        setRemoveBusy(true);
                        try {
                          await onRemoveFromLibrary(series);
                        } finally {
                          setRemoveBusy(false);
                          setConfirmingRemove(false);
                        }
                      }}
                      className="px-2.5 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-[11px] font-bold disabled:opacity-50"
                    >
                      {removeBusy ? '...' : 'Confirmer'}
                    </button>
                    <button
                      type="button"
                      disabled={removeBusy}
                      onClick={() => setConfirmingRemove(false)}
                      className="px-2 py-1 rounded-md bg-slate-200 dark:bg-[#23293a] text-slate-700 dark:text-slate-200 text-[11px] font-semibold"
                    >
                      Annuler
                    </button>
                  </div>
                ) : (
                  <button
                    type="button"
                    onClick={() => setConfirmingRemove(true)}
                    className="inline-flex items-center gap-1.5 px-3 py-2.5 rounded-lg border border-rose-500/35 bg-rose-500/10 hover:bg-rose-500/20 text-rose-600 dark:text-rose-300 text-xs font-semibold transition-colors whitespace-nowrap"
                  >
                    <Trash2 className="h-3.5 w-3.5" aria-hidden="true" />
                    <span>Retirer de la bibliothèque</span>
                  </button>
                )
              )}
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
              Chapitres Locaux ({series.chapters.length})
            </button>
            <button
              type="button"
              onClick={() => {
                setDetailTab('remote');
                if (remoteData || loadingRemote) return;
                void loadRemoteChapters();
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
            series.chapters.length > 0 ? (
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
                    setCheckedFolders(allSelected ? [] : series.chapters.map((c) => c.folder))
                  }
                  className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
                >
                  {allSelected ? 'Tout désélectionner' : 'Tout sélectionner'}
                </button>
                {checkedFolders.length > 0 && onSeriesAutoAll && (
                  <button
                    type="button"
                    onClick={() => {
                      const ordered = series.chapters
                        .filter((c) => checkedFolders.includes(c.folder))
                        .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title))
                        .map((c) => c.folder);
                      onSeriesAutoAll(ordered, series.name, true, seriesGlossaryMode);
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
                Aucun chapitre local
              </span>
            )
          ) : (
            <span className="text-xs text-slate-500 dark:text-slate-400">
              Chapitres disponibles sur le site source
            </span>
          )}
        </div>

        {detailTab === 'remote' ? (
          <RemoteChapters
            series={series}
            remoteData={remoteData}
            loading={loadingRemote}
            error={remoteError}
            extPhase={remoteExtPhase}
            onRetry={() => {
              void loadRemoteChapters(false);
            }}
            onRefresh={() => {
              void loadRemoteChapters(true);
            }}
            onCaptureImported={onCaptureImported}
            onRefreshCaptures={onRefreshCaptures}
            onNotify={onNotify}
          />
        ) : series.chapters.length === 0 ? (
          <div className="py-12 px-6 text-center space-y-3">
            <Globe className="h-8 w-8 mx-auto text-indigo-500/70" aria-hidden="true" />
            <h3 className="text-sm font-bold text-slate-900 dark:text-white">
              Aucun chapitre local
            </h3>
            <p className="text-xs text-slate-500 dark:text-slate-400 max-w-md mx-auto">
              Ce manhwa est conservé dans votre bibliothèque. Importez ses chapitres depuis l&apos;onglet Distants.
            </p>
            <button
              type="button"
              onClick={() => {
                setDetailTab('remote');
                if (!remoteData && !loadingRemote) {
                  void loadRemoteChapters();
                }
              }}
              className="inline-flex items-center gap-1.5 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold transition-colors"
            >
              <Globe className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Voir les chapitres distants</span>
            </button>
          </div>
        ) : (
          <div className="divide-y divide-slate-200/80 dark:divide-[#1f2536]">
            {(chapterSortAsc ? [...series.chapters].reverse() : series.chapters).map((chapter) => {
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
                        aria-label={`Select ${cleanChapterDisplayName(chapter.title || chapter.folder)}`}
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
                          {formatShortChapterBadge(chapter)} — {cleanChapterDisplayName(chapter.title || chapter.folder)}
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
                        {chapter.images_incomplete && (
                          <span
                            title="Images manquantes ou corrompues — cliquez sur Réparer pour re-télécharger et récupérer les traductions."
                            className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-700 dark:text-amber-300 text-[10px] font-bold"
                          >
                            <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                            <span>
                              Incomplet
                              {chapter.images_integrity
                                ? ` (${chapter.images_integrity.saved}/${chapter.images_integrity.requested})`
                                : ''}
                            </span>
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
                        {flaggedInfo?.chapters[chapter.folder] &&
                          flaggedInfo.chapters[chapter.folder].flagged > 0 && (
                            <button
                              type="button"
                              onClick={() =>
                                onOpenChapter(chapter, false, 'editor', {
                                  flaggedOnly: true,
                                  pageIdx:
                                    flaggedInfo.chapters[chapter.folder].first_flagged_page_idx ?? 0,
                                })
                              }
                              title="Ouvrir directement dans l'éditeur de bulles (filtré sur à revoir)"
                              className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/15 hover:bg-amber-500/25 text-amber-700 dark:text-amber-300 text-[10px] font-bold transition-colors"
                            >
                              <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                              <span>{flaggedInfo.chapters[chapter.folder].flagged} à revoir</span>
                            </button>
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
                        <span aria-hidden="true">·</span>
                        <select
                          aria-label={`Catégorie pour ${cleanChapterDisplayName(chapter.title || chapter.folder)}`}
                          disabled={chapterCategoryBusy === chapter.folder}
                          value={normalizeCategoryId(chapter.category || series.category)}
                          onChange={async (e) => {
                            const nextCat = normalizeCategoryId(e.target.value);
                            setChapterCategoryBusy(chapter.folder);
                            try {
                              await updateChapterCategory(chapter.folder, nextCat);
                              await onRefreshCaptures?.();
                              onNotify?.(
                                'Catégorie chapitre',
                                `${formatChapterLabel(chapter)} → ${getCategoryLabel(nextCat)}.`,
                                'success'
                              );
                            } catch (err) {
                              onNotify?.(
                                'Erreur catégorie',
                                err instanceof Error ? err.message : 'Impossible de modifier la catégorie.',
                                'error'
                              );
                            } finally {
                              setChapterCategoryBusy(null);
                            }
                          }}
                          className="px-1.5 py-0.5 rounded border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-[11px] font-medium text-slate-700 dark:text-slate-300 disabled:opacity-50"
                        >
                          <option value="">{UNCATEGORIZED_LABEL}</option>
                          {DATASET_CATEGORIES.map((cat) => (
                            <option key={cat.id} value={cat.id}>
                              {cat.shortLabel}
                            </option>
                          ))}
                        </select>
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
                      onClick={() => {
                        const preflight = inspectChapterForAutoAll(chapter);
                        if (decideAutoAllAction(preflight) === 'run_immediately') {
                          onOpenChapter(chapter, true);
                          return;
                        }
                        setAutoAllChapter({ chapter, preflight });
                      }}
                      className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs font-semibold bg-indigo-600/10 dark:bg-indigo-500/15 hover:bg-indigo-600/20 dark:hover:bg-indigo-500/25 text-indigo-700 dark:text-indigo-300 border border-indigo-500/25 transition-colors whitespace-nowrap"
                    >
                      <Play className="h-3 w-3 fill-current" aria-hidden="true" />
                      <span>Auto All</span>
                    </button>

                    {chapter.url && (
                      <button
                        type="button"
                        disabled={repairBusyFolder === chapter.folder}
                        onClick={() => setConfirmRepairChapter(chapter)}
                        title="Re-télécharger les images manquantes, réutiliser les traductions et récupérer les bulles OCR manquées"
                        aria-label={`Réparer ${cleanChapterDisplayName(chapter.title || chapter.folder)}`}
                        className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg text-xs font-semibold border transition-colors disabled:opacity-45 whitespace-nowrap ${
                          chapter.images_incomplete
                            ? 'border-amber-500/50 bg-amber-500/20 hover:bg-amber-500/30 text-amber-800 dark:text-amber-200'
                            : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1e2436]'
                        }`}
                      >
                        <Wrench className="h-3 w-3" aria-hidden="true" />
                        <span>{repairBusyFolder === chapter.folder ? '...' : 'Réparer'}</span>
                      </button>
                    )}

                    <button
                      type="button"
                      onClick={async () => {
                        try {
                          await onAddToDataset(chapter.folder);
                        } catch (err) {
                          onNotify?.(
                            'Erreur Dataset',
                            err instanceof Error ? err.message : 'Impossible d\u2019ajouter au dataset.',
                            'error'
                          );
                        }
                      }}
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

                    {!(chapter.local_images_purged && !chapter.drive_file_id) && (
                      <div className="inline-flex items-center rounded-lg border border-slate-200 dark:border-[#23293a] overflow-hidden">
                        <a
                          href={getChapterExportUrl(
                            chapter.folder,
                            'cbz',
                            chapter.has_typeset ? 'translated' : 'raw'
                          )}
                          title={`Télécharger ${chapter.has_typeset ? 'AR' : 'RAW'} en .cbz (Mihon / Tachiyomi)`}
                          className="inline-flex items-center gap-1 px-2 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1e2436] border-r border-slate-200 dark:border-[#23293a] transition-colors whitespace-nowrap"
                        >
                          <Download className="h-3 w-3 text-emerald-500" aria-hidden="true" />
                          <span>CBZ</span>
                        </a>
                        <a
                          href={getChapterExportUrl(
                            chapter.folder,
                            'pdf',
                            chapter.has_typeset ? 'translated' : 'raw'
                          )}
                          title={`Télécharger ${chapter.has_typeset ? 'AR' : 'RAW'} en .pdf`}
                          className="inline-flex items-center gap-1 px-2 py-1.5 text-[11px] font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1e2436] transition-colors whitespace-nowrap"
                        >
                          <span>PDF</span>
                        </a>
                      </div>
                    )}

                    {confirmDeleteFolder === chapter.folder ? (
                      <div className="inline-flex items-center gap-1">
                        <button
                          type="button"
                          onClick={async () => {
                            try {
                              await onDeleteChapter(chapter.folder);
                            } catch (err) {
                              onNotify?.(
                                'Erreur suppression',
                                err instanceof Error ? err.message : 'Impossible de supprimer ce chapitre.',
                                'error'
                              );
                            } finally {
                              setConfirmDeleteFolder(null);
                            }
                          }}
                          className="px-2 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-[10px] font-bold"
                        >
                          Oui
                        </button>
                        <button
                          type="button"
                          onClick={() => setConfirmDeleteFolder(null)}
                          className="px-2 py-1 rounded-md bg-slate-200 dark:bg-[#23293a] text-slate-700 dark:text-slate-200 text-[10px] font-semibold"
                        >
                          Non
                        </button>
                      </div>
                    ) : (
                      <button
                        type="button"
                        onClick={() => setConfirmDeleteFolder(chapter.folder)}
                        title="Supprimer les images (conserve les données JSON pour l'entraînement)"
                        aria-label={`Delete ${cleanChapterDisplayName(chapter.title || chapter.folder)}`}
                        className="p-1.5 rounded-lg text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                      >
                        <Trash2 className="h-4 w-4" aria-hidden="true" />
                      </button>
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        )}
      </section>

      <ConfirmDialog
        open={autoAllChapter !== null}
        title={
          autoAllChapter?.preflight.state === 'completed'
            ? 'Chapitre déjà traduit'
            : 'Progression existante détectée'
        }
        description="Choisissez de continuer à partir de la progression actuelle ou de recommencer depuis le début (les images brutes, cover.* et les métadonnées du chapitre sont préservées)."
        confirmLabel="Continuer"
        secondaryLabel={autoAllResetBusy ? 'Réinitialisation...' : 'Recommencer depuis le début'}
        secondaryVariant="warning"
        cancelLabel="Annuler"
        variant="default"
        busy={autoAllResetBusy}
        onConfirm={() => {
          const target = autoAllChapter?.chapter;
          setAutoAllChapter(null);
          if (!target) return;
          void (async () => {
            try {
              const gm = readStoredGlossaryMode();
              await startPipelineJob({
                folder: target.folder,
                lang: toConcretePipelineLang(target.lang || series.lang),
                series: target.series || series.name,
                auto_stitch: true,
                run_ocr: true,
                run_translate: true,
                run_typeset: true,
                stream_pages: true,
                resume: true,
                ctx_window: 1,
                auto_glossary: gm !== 'off',
                glossary_mode: gm,
              });
              onOpenChapter(target, false);
            } catch (err) {
              onNotify?.(
                'Erreur Auto All',
                err instanceof Error ? err.message : 'Impossible de reprendre le chapitre.',
                'error'
              );
            }
          })();
        }}
        onSecondary={() => {
          const target = autoAllChapter?.chapter;
          if (!target) return;
          setAutoAllResetBusy(true);
          void (async () => {
            try {
              await resetCapturePipeline(target.folder);
              await onRefreshCaptures?.();
              setAutoAllChapter(null);
              onOpenChapter(target, true);
            } catch (err) {
              onNotify?.(
                'Impossible de réinitialiser',
                err instanceof Error ? err.message : 'Erreur lors de la réinitialisation du chapitre.',
                'error'
              );
            } finally {
              setAutoAllResetBusy(false);
            }
          })();
        }}
        onCancel={() => setAutoAllChapter(null)}
      >
        {autoAllChapter && (
          <div className="mt-2 flex flex-wrap items-center gap-2 text-[11px]">
            <span
              className={`px-2 py-0.5 rounded-full font-bold ${
                autoAllChapter.preflight.state === 'completed'
                  ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                  : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
              }`}
            >
              {autoAllChapter.preflight.state === 'completed' ? 'Terminé' : 'En cours / Partiel'}
            </span>
            <span className="text-slate-600 dark:text-slate-300">
              {autoAllChapter.preflight.summaryText}
            </span>
          </div>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={confirmRepairChapter !== null}
        title="Réparer les images et relancer Auto ?"
        description="Les images manquantes seront re-téléchargées en place (cover.* préservée). Les traductions existantes seront réutilisées automatiquement, seules les nouvelles bulles seront traduites, et les bulles OCR manquées entre deux voisines seront récupérées."
        confirmLabel="Réparer & Lancer"
        variant="warning"
        onConfirm={() => {
          void handleConfirmRepairChapter();
        }}
        onCancel={() => setConfirmRepairChapter(null)}
      />

      {(() => {
        const eligibleForDialog = [...series.chapters]
          .sort((a, b) => parseChapterNumber(a.chapter, a.title) - parseChapterNumber(b.chapter, b.title))
          .filter(
            (c) =>
              c.has_ocr ||
              c.has_translation ||
              (c.translated_pages_count ?? 0) > 0 ||
              (c.pipeline_state && c.pipeline_state !== 'clean')
          );
        return (
          <ConfirmDialog
            open={confirmSeriesGlossary}
            title="Auto-Glossaire (Toute la série)"
            description={`Analyser ${eligibleForDialog.length} chapitre(s) déjà OCR'd/traduits (GLiNER CPU · 0s swap → Hy-MT3). L'OCR et la traduction ne seront PAS relancés, et les entrées existantes de votre glossaire seront strictement préservées.`}
            confirmLabel={`Lancer (${eligibleForDialog.length} ch.)`}
            variant="default"
            busy={seriesGlossaryBusy}
            onConfirm={() => {
              if (eligibleForDialog.length === 0) {
                setConfirmSeriesGlossary(false);
                return;
              }
              setSeriesGlossaryBusy(true);
              void (async () => {
                try {
                  const res = await startSeriesGlossaryJob({
                    series: series.name,
                    folders: eligibleForDialog.map((c) => c.folder),
                    auto_merge: true,
                  });
                  setConfirmSeriesGlossary(false);
                  onOpenJobs?.();
                  onNotify?.(
                    'Auto-Glossaire Série lancé',
                    `${series.name} — ${res.eligible_chapters} chapitre(s) en file (suivi dans Jobs & Suivi).`,
                    'success'
                  );
                } catch (err) {
                  onNotify?.(
                    'Erreur Auto-Glossaire',
                    err instanceof Error ? err.message : 'Impossible de lancer le job de glossaire.',
                    'error'
                  );
                } finally {
                  setSeriesGlossaryBusy(false);
                }
              })();
            }}
            onCancel={() => setConfirmSeriesGlossary(false)}
          />
        );
      })()}
    </div>
  );
}
