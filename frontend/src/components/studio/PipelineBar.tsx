import { useEffect, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  BookOpen,
  Download,
  Eye,
  FileJson,
  Grid2x2,
  HelpCircle,
  Image as ImageIcon,
  Languages,
  Layers,
  Play,
  ScanText,
  Sparkles,
  Square,
  Type,
  Wrench,
  X,
} from 'lucide-react';
import type {
  CaptureDetail,
  CaptureSummary,
  GlossaryMode,
  PendingGlossaryDraft,
  PipelineJobEvent,
  PipelineLang,
  StudioViewMode,
} from '../../types/scanflow';
import { PIPELINE_LANG_OPTIONS, toPipelineLang } from '../../utils/lang';
import {
  autoGenerateGlossary,
  getChapterExportUrl,
  syncCaptureToDrive,
} from '../../services/api';
import { formatEta } from '../../utils/bubbleCanvas';
import {
  cleanChapterDisplayName,
  cleanSeriesDisplayName,
  formatShortChapterBadge,
} from '../../utils/chapterHelpers';
import { useExtensionVersion } from '../../hooks/useExtensionVersion';
import { isWebtoonSnapInstalled, reimportChapterImagesWithFallback } from '../../utils/extensionBridge';
import { ConfirmDialog } from '../ConfirmDialog';

export interface PipelineRunOptions {
  run_ocr: boolean;
  run_translate: boolean;
  run_typeset: boolean;
  resume?: boolean;
  flagged_only?: boolean;
  bypass_tm_cache?: boolean;
  repair_from_prev?: boolean;
  skipDirtyConfirm?: boolean;
  label: string;
}

export interface PipelineBarProps {
  chapter: CaptureSummary;
  detail: CaptureDetail | null;
  viewMode: StudioViewMode;
  onSelectViewMode: (mode: StudioViewMode) => void;
  onBackToLibrary: () => void;
  pipelineLang: PipelineLang;
  onChangePipelineLang: (lang: PipelineLang) => void;
  selectedGlossary: string;
  onChangeSelectedGlossary: (series: string) => void;
  glossarySeriesList: string[];
  smartStitch: boolean;
  onChangeSmartStitch: (val: boolean) => void;
  glossaryMode?: GlossaryMode;
  onChangeGlossaryMode?: (mode: GlossaryMode) => void;
  overwriteManualEdits: boolean;
  onChangeOverwriteManualEdits: (val: boolean) => void;
  totalManualEdits: number;
  totalNeedsReview: number;
  onOpenFlaggedEditor: () => void;
  hasUnsavedEdits: boolean;
  onOpenShortcuts: () => void;
  activeJob: PipelineJobEvent | null;
  onRunPipeline: (opts: PipelineRunOptions) => void;
  onRequestAutoAll?: () => void;
  onCancelJob: () => void;
  onDismissJob: () => void;
  effectiveArabic: boolean;
  onSetShowArabic: (val: boolean) => void;
  peekingOriginal: boolean;
  onSetPeekingOriginal: (val: boolean) => void;
  onOpenGlossaryDraft?: (draft: PendingGlossaryDraft) => void;
  onRefreshCaptures: () => Promise<void>;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

export function PipelineBar({
  chapter,
  detail,
  viewMode,
  onSelectViewMode,
  onBackToLibrary,
  pipelineLang,
  onChangePipelineLang,
  selectedGlossary,
  onChangeSelectedGlossary,
  glossarySeriesList,
  smartStitch,
  onChangeSmartStitch,
  glossaryMode = 'off',
  onChangeGlossaryMode,
  overwriteManualEdits,
  onChangeOverwriteManualEdits,
  totalManualEdits,
  totalNeedsReview,
  onOpenFlaggedEditor,
  hasUnsavedEdits,
  onOpenShortcuts,
  activeJob,
  onRunPipeline,
  onRequestAutoAll,
  onCancelJob,
  onDismissJob,
  effectiveArabic,
  onSetShowArabic,
  peekingOriginal,
  onSetPeekingOriginal,
  onOpenGlossaryDraft,
  onRefreshCaptures,
  onNotify,
  onLog,
}: PipelineBarProps) {
  const extVersion = useExtensionVersion();
  const [autoGlossaryBusy, setAutoGlossaryBusy] = useState(false);
  const [repairBusy, setRepairBusy] = useState(false);
  const [confirmRepairOpen, setConfirmRepairOpen] = useState(false);
  const [exportOpen, setExportOpen] = useState(false);
  const exportMenuRef = useRef<HTMLDivElement | null>(null);

  const integrity = detail?.images_integrity ?? chapter.images_integrity ?? null;
  const isImagesIncomplete = Boolean(chapter.images_incomplete || detail?.images_incomplete);
  const chapterSourceUrl = (chapter.url || detail?.url || '').trim();
  const displaySeries = cleanSeriesDisplayName(chapter.series || chapter.title || chapter.folder);
  const chapterBadge = formatShortChapterBadge(chapter);
  const displayTitle = cleanChapterDisplayName(chapter.title || chapter.folder);

  const handleConfirmRepair = async () => {
    setConfirmRepairOpen(false);
    if (!chapterSourceUrl) return;
    setRepairBusy(true);
    try {
      onLog('Repair', `Re-téléchargement en place pour ${chapter.folder}...`, 'info');
      const res = await reimportChapterImagesWithFallback({
        folder: chapter.folder,
        chapterUrl: chapterSourceUrl,
        title: chapter.title,
        series: chapter.series,
        chapter: chapter.chapter,
        lang: pipelineLang === 'auto' ? (chapter.lang || 'kr') : pipelineLang,
        coverUrl: chapter.cover_url || undefined,
        extensionInstalled: extVersion.installed || isWebtoonSnapInstalled(),
        onProgress: (st) => {
          onLog('Repair', st.statusText, 'info');
        },
      });
      if (!res.ok) {
        onNotify('Échec de la réparation', res.error, res.blocked ? 'warning' : 'error');
        return;
      }
      await onRefreshCaptures();
      onNotify(
        'Images re-téléchargées',
        `${res.savedCount}/${res.requestedCount} images prêtes — lancement de la réparation auto…`,
        res.imagesIntegrity.complete ? 'info' : 'warning'
      );
      onRunPipeline({
        run_ocr: true,
        run_translate: true,
        run_typeset: true,
        repair_from_prev: true,
        skipDirtyConfirm: true,
        label: 'Réparation Auto',
      });
    } catch (err) {
      onNotify(
        'Erreur réparation',
        err instanceof Error ? err.message : 'Erreur lors du re-téléchargement.',
        'error'
      );
    } finally {
      setRepairBusy(false);
    }
  };

  useEffect(() => {
    if (!exportOpen) return;
    const onPointerDown = (e: MouseEvent) => {
      if (exportMenuRef.current && !exportMenuRef.current.contains(e.target as Node)) {
        setExportOpen(false);
      }
    };
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === 'Escape') {
        setExportOpen(false);
      }
    };
    window.addEventListener('mousedown', onPointerDown);
    window.addEventListener('keydown', onKeyDown);
    return () => {
      window.removeEventListener('mousedown', onPointerDown);
      window.removeEventListener('keydown', onKeyDown);
    };
  }, [exportOpen]);

  const handleExport = (kind: 'cbz' | 'pdf' | 'raw_cbz' | 'json') => {
    setExportOpen(false);
    if (!detail || !chapter) return;

    if (kind === 'json') {
      const payload = JSON.stringify(
        {
          folder: detail.folder,
          title: detail.title,
          lang: toPipelineLang(detail.lang, { allowAuto: true, fallback: 'kr' }),
          pages: detail.translated_pages,
        },
        null,
        2
      );
      const blob = new Blob([payload], { type: 'application/json' });
      const url = URL.createObjectURL(blob);
      const a = document.createElement('a');
      a.href = url;
      a.download = `${detail.folder}_bubbles.json`;
      a.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
      onNotify('Exported JSON', `${detail.folder}_bubbles.json downloaded.`, 'success');
      return;
    }

    const format = kind === 'pdf' ? 'pdf' : 'cbz';
    const mode = kind === 'raw_cbz' ? 'raw' : 'translated';
    const ext = format;
    const dlUrl = getChapterExportUrl(chapter.folder, format, mode);
    const a = document.createElement('a');
    a.href = dlUrl;
    a.download = `${chapter.folder}_${mode === 'translated' ? 'ar' : 'raw'}.${ext}`;
    a.click();
    const label =
      kind === 'pdf'
        ? 'Translated PDF (.pdf)'
        : kind === 'raw_cbz'
          ? 'Raw Images CBZ (.cbz)'
          : 'Translated CBZ (.cbz)';
    onLog('Export', `Téléchargement ${label} pour ${chapter.folder}`, 'success');
    onNotify(
      `Export ${label} lancé`,
      `${detail.images.length} pages en cours de téléchargement.`,
      'success'
    );
  };

  return (
    <>
      {/* Compact Studio Top Action Bar */}
      <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-3 space-y-3">
        <div className="flex flex-wrap items-center justify-between gap-3">
          {/* Chapter Title & Back */}
          <div className="flex items-center gap-2.5 min-w-0">
            <button
              type="button"
              onClick={onBackToLibrary}
              aria-label="Back to library"
              className="p-2 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] text-slate-600 dark:text-slate-300 shrink-0"
            >
              <ArrowLeft className="h-4 w-4" />
            </button>
            <div className="min-w-0">
              <div className="flex items-center gap-2 text-[11px] font-medium text-slate-500 dark:text-slate-400">
                <span className="min-w-0 truncate" title={displaySeries}>
                  {displaySeries}
                </span>
                <span
                  data-testid="studio-chapter-badge"
                  className="shrink-0 px-1.5 py-0.5 rounded-full bg-indigo-500/15 text-indigo-600 dark:text-indigo-300 font-mono-tabular text-[10px] font-bold whitespace-nowrap"
                >
                  {chapterBadge}
                </span>
                {isImagesIncomplete && (
                  <span
                    title="Certaines images manquent ou sont corrompues — utilisez Réparer images + Auto."
                    className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-700 dark:text-amber-300 text-[10px] font-bold shrink-0"
                  >
                    <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                    <span>
                      Incomplet{integrity ? ` (${integrity.saved}/${integrity.requested})` : ''}
                    </span>
                  </span>
                )}
              </div>
              <h1
                className="text-sm font-bold text-slate-900 dark:text-white truncate max-w-xs sm:max-w-md"
                title={displayTitle}
              >
                {displayTitle}
              </h1>
            </div>
          </div>

          {/* View Mode Tabs */}
          <div
            role="tablist"
            aria-label="Studio view modes"
            className="inline-flex max-w-full overflow-x-auto items-center p-1 rounded-lg bg-slate-100 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a]"
          >
            {[
              { id: 'webtoon' as const, label: 'Webtoon', icon: Layers },
              { id: 'lecture' as const, label: 'Lecture', icon: BookOpen },
              { id: 'editor' as const, label: 'Bubble Editor', icon: ScanText },
              { id: 'grid' as const, label: 'Grid', icon: Grid2x2 },
              { id: 'single' as const, label: 'Single Page', icon: ImageIcon },
            ].map((m) => {
              const Icon = m.icon;
              return (
                <button
                  key={m.id}
                  role="tab"
                  aria-selected={viewMode === m.id}
                  type="button"
                  onClick={() => onSelectViewMode(m.id)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-md text-xs font-semibold transition-colors whitespace-nowrap ${
                    viewMode === m.id
                      ? 'bg-white dark:bg-[#1f263b] text-slate-900 dark:text-white shadow-xs'
                      : 'text-slate-600 dark:text-slate-400 hover:text-slate-900 dark:hover:text-slate-200'
                  }`}
                >
                  <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                  <span>{m.label}</span>
                </button>
              );
            })}
          </div>
        </div>

        {/* Pipeline Controls Row */}
        <div className="pt-2.5 border-t border-slate-200/80 dark:border-[#1f2536] flex flex-wrap items-center justify-between gap-2.5">
          {/* Left: Language, Glossary, Smart Stitch */}
          <div className="flex flex-wrap items-center gap-2">
            <select
              aria-label="Source language"
              value={pipelineLang}
              onChange={(e) => onChangePipelineLang(e.target.value as PipelineLang)}
              className="px-2.5 py-1.5 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-800 dark:text-slate-200"
            >
              {PIPELINE_LANG_OPTIONS.map((opt) => (
                <option key={opt.value} value={opt.value}>
                  {opt.label}
                </option>
              ))}
            </select>

            <select
              aria-label="Series glossary"
              value={selectedGlossary}
              onChange={(e) => onChangeSelectedGlossary(e.target.value)}
              className="px-2.5 py-1.5 text-xs font-medium rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-slate-800 dark:text-slate-200 max-w-[190px] truncate"
            >
              <option value="">Glossary: None</option>
              {glossarySeriesList.map((s) => (
                <option key={s} value={s}>
                  Glossary: {s}
                </option>
              ))}
            </select>

            <button
              type="button"
              disabled={autoGlossaryBusy || !chapter}
              onClick={async () => {
                if (!chapter) return;
                const targetSeries =
                  selectedGlossary ||
                  (chapter.series || chapter.title || chapter.folder)
                    .toLowerCase()
                    .replace(/[^a-z0-9]+/g, '_')
                    .replace(/^_+|_+$/g, '')
                    .slice(0, 40) ||
                  'default';
                setAutoGlossaryBusy(true);
                try {
                  const res = await autoGenerateGlossary(targetSeries, chapter.folder);
                  onChangeSelectedGlossary(res.series);
                  if (res.added <= 0) {
                    onNotify('Auto Glossary', 'Aucun nouveau terme détecté à proposer pour ce chapitre.', 'info');
                  } else {
                    onLog('Glossary', `Draft GLiNER prêt: ${res.added} terme(s) pour "${res.series}".`, 'info');
                    onNotify(
                      'Auto Glossary Draft Ready',
                      `${res.added} terme(s) proposés pour "${res.series}". Validez-les avant sauvegarde.`,
                      'info'
                    );
                    onOpenGlossaryDraft?.({
                      series: res.series,
                      folder: chapter.folder,
                      entries: res.draft_entries || {},
                      private: res.private,
                    });
                  }
                } catch (err) {
                  onNotify('Auto Glossary Error', err instanceof Error ? err.message : 'Erreur NER', 'error');
                } finally {
                  setAutoGlossaryBusy(false);
                }
              }}
              title="Extraire automatiquement le glossaire avec GLiNER NER + Hy-MT3"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-medium rounded-lg border border-indigo-500/30 bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 disabled:opacity-50 transition-colors whitespace-nowrap"
            >
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{autoGlossaryBusy ? 'NER...' : 'Auto Glossary'}</span>
            </button>

            <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs font-medium text-slate-700 dark:text-slate-300 cursor-pointer select-none whitespace-nowrap">
              <input
                type="checkbox"
                checked={smartStitch}
                onChange={(e) => onChangeSmartStitch(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-indigo-600 focus:ring-indigo-500"
              />
              <span>Smart Stitch</span>
            </label>

            {onChangeGlossaryMode && (
              <select
                aria-label="Mode Auto-Glossaire"
                value={glossaryMode}
                onChange={(e) => onChangeGlossaryMode(e.target.value as GlossaryMode)}
                title={
                  glossaryMode === 'after'
                    ? 'Lecture instantanée (Streaming) — le glossaire GLiNER tourne en arrière-plan après la traduction, avec traduction auto via Hy-MT3-7B puis retour 1.8B.'
                    : glossaryMode === 'before'
                      ? 'Qualité batch — extrait le glossaire GLiNER avant la traduction et traduit les nouveaux termes avec Hy-MT3-7B (retour auto 1.8B).'
                      : 'Auto-Glossaire désactivé — utilise uniquement le glossaire existant.'
                }
                className="px-2.5 py-1.5 text-xs font-medium rounded-lg border border-indigo-500/30 bg-indigo-500/5 text-indigo-700 dark:text-indigo-300"
              >
                <option value="off">Glossaire: Off</option>
                <option value="after">Glossaire: Après (Lecture ⚡)</option>
                <option value="before">Glossaire: Avant (Qualité)</option>
              </select>
            )}

            <label
              title="By default, bubbles edited by you are preserved when re-running OCR or Translate."
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs font-medium text-slate-700 dark:text-slate-300 cursor-pointer select-none whitespace-nowrap"
            >
              <input
                type="checkbox"
                checked={overwriteManualEdits}
                onChange={(e) => onChangeOverwriteManualEdits(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-amber-600 focus:ring-amber-500"
              />
              <span>
                Overwrite manual{totalManualEdits > 0 ? ` (${totalManualEdits})` : ''}
              </span>
            </label>

            {detail && (detail.translated_pages.length > 0 || detail.ocr_pages.length > 0) && (
              <button
                type="button"
                onClick={onOpenFlaggedEditor}
                title="Open Bubble Editor filtered to bubbles flagged needs_review"
                className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border text-xs font-semibold transition-colors whitespace-nowrap ${
                  totalNeedsReview > 0
                    ? 'border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300 hover:bg-amber-500/25'
                    : 'border-emerald-500/30 bg-emerald-500/10 text-emerald-700 dark:text-emerald-300'
                }`}
              >
                <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                <span>
                  {totalNeedsReview > 0 ? `Needs review: ${totalNeedsReview}` : '0 to review'}
                </span>
              </button>
            )}

            {totalNeedsReview > 0 && (
              <button
                type="button"
                disabled={activeJob?.status === 'running'}
                onClick={() =>
                  onRunPipeline({
                    run_ocr: false,
                    run_translate: true,
                    run_typeset: true,
                    flagged_only: true,
                    bypass_tm_cache: true,
                    label: 'Retraduire signalés',
                  })
                }
                title="Retraduire uniquement les bulles signalées (needs_review) en ignorant le cache TM"
                className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-amber-500/50 bg-amber-500/20 hover:bg-amber-500/30 text-amber-800 dark:text-amber-200 text-xs font-bold disabled:opacity-50 transition-colors whitespace-nowrap"
              >
                <Languages className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Retraduire signalés ({totalNeedsReview})</span>
              </button>
            )}

            {hasUnsavedEdits && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-amber-500/50 bg-amber-500/15 text-amber-700 dark:text-amber-300 text-xs font-semibold animate-pulse whitespace-nowrap">
                Unsaved changes
              </span>
            )}

            <button
              type="button"
              onClick={onOpenShortcuts}
              title="Keyboard shortcuts (?)"
              aria-label="Show keyboard shortcuts"
              className="inline-flex items-center gap-1 px-2 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs font-semibold text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
            >
              <HelpCircle className="h-3.5 w-3.5" aria-hidden="true" />
              <span>?</span>
            </button>
          </div>

          {/* Center/Right: Auto All + Individual Stages + Original/AR Peek + Export */}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              disabled={activeJob?.status === 'running'}
              onClick={() => {
                if (onRequestAutoAll) {
                  onRequestAutoAll();
                } else {
                  onRunPipeline({ run_ocr: true, run_translate: true, run_typeset: true, label: 'Auto All' });
                }
              }}
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-xs font-bold shadow-md shadow-indigo-500/25 disabled:opacity-50 transition-all whitespace-nowrap"
            >
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Auto All</span>
            </button>

            <button
              type="button"
              disabled={activeJob?.status === 'running'}
              onClick={() =>
                onRunPipeline({
                  run_ocr: true,
                  run_translate: true,
                  run_typeset: true,
                  resume: true,
                  label: 'Resume Auto All',
                })
              }
              title="Reprendre le traitement exactement là où il s'est arrêté (sans refaire les pages déjà prêtes)"
              className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-emerald-500/40 bg-emerald-500/15 hover:bg-emerald-500/25 text-emerald-600 dark:text-emerald-300 text-xs font-bold disabled:opacity-50 transition-all whitespace-nowrap"
            >
              <Play className="h-3.5 w-3.5 fill-current" aria-hidden="true" />
              <span>Resume</span>
            </button>

            {chapterSourceUrl && (
              <button
                type="button"
                disabled={activeJob?.status === 'running' || repairBusy}
                onClick={() => setConfirmRepairOpen(true)}
                title="Re-télécharger les images manquantes, réutiliser les traductions existantes et récupérer les bulles OCR manquées"
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border text-xs font-bold disabled:opacity-50 transition-all whitespace-nowrap ${
                  isImagesIncomplete
                    ? 'border-amber-500/60 bg-amber-500/20 hover:bg-amber-500/30 text-amber-800 dark:text-amber-200'
                    : 'border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] hover:bg-slate-100 dark:hover:bg-[#1a2030] text-slate-700 dark:text-slate-200'
                }`}
              >
                <Wrench className="h-3.5 w-3.5" aria-hidden="true" />
                <span>{repairBusy ? 'Réparation...' : 'Réparer images + Auto'}</span>
              </button>
            )}

            <div className="inline-flex items-center rounded-lg border border-slate-200 dark:border-[#23293a] overflow-hidden">
              <button
                type="button"
                disabled={activeJob?.status === 'running'}
                onClick={() =>
                  onRunPipeline({ run_ocr: true, run_translate: false, run_typeset: false, label: 'OCR' })
                }
                className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] border-r border-slate-200 dark:border-[#23293a] disabled:opacity-50 whitespace-nowrap"
              >
                <ScanText className="h-3.5 w-3.5 text-amber-500" aria-hidden="true" />
                <span>OCR</span>
              </button>
              <button
                type="button"
                disabled={activeJob?.status === 'running'}
                onClick={() =>
                  onRunPipeline({ run_ocr: false, run_translate: true, run_typeset: false, label: 'Translate (AR)' })
                }
                className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] border-r border-slate-200 dark:border-[#23293a] disabled:opacity-50 whitespace-nowrap"
              >
                <Languages className="h-3.5 w-3.5 text-indigo-500" aria-hidden="true" />
                <span>Translate (AR)</span>
              </button>
              <button
                type="button"
                disabled={activeJob?.status === 'running'}
                onClick={() =>
                  onRunPipeline({ run_ocr: false, run_translate: false, run_typeset: true, label: 'Typeset (AR)' })
                }
                className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-50 whitespace-nowrap"
              >
                <Type className="h-3.5 w-3.5 text-emerald-500" aria-hidden="true" />
                <span>Typeset (AR)</span>
              </button>
            </div>

            {/* Original / AR toggle + Hold-to-Peek */}
            <div className="inline-flex items-center rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-100 dark:bg-[#0b0d14] p-0.5">
              <button
                type="button"
                onClick={() => onSetShowArabic(false)}
                className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                  !effectiveArabic
                    ? 'bg-white dark:bg-[#22293e] text-slate-900 dark:text-white shadow-xs'
                    : 'text-slate-500 dark:text-slate-400'
                }`}
              >
                Original
              </button>
              <button
                type="button"
                onClick={() => onSetShowArabic(true)}
                className={`px-2.5 py-1 text-xs font-semibold rounded-md transition-colors whitespace-nowrap ${
                  effectiveArabic
                    ? 'bg-emerald-600 text-white shadow-xs'
                    : 'text-slate-500 dark:text-slate-400'
                }`}
              >
                AR
              </button>
            </div>

            <button
              type="button"
              onPointerDown={() => onSetPeekingOriginal(true)}
              onPointerUp={() => onSetPeekingOriginal(false)}
              onPointerLeave={() => onSetPeekingOriginal(false)}
              title="Press and hold (or hold Spacebar) to peek at Original"
              className={`inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border text-xs font-medium transition-colors whitespace-nowrap ${
                peekingOriginal
                  ? 'border-amber-500 bg-amber-500/15 text-amber-600 dark:text-amber-300'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
              }`}
            >
              <Eye className="h-3.5 w-3.5" aria-hidden="true" />
              <span className="hidden xl:inline">Hold Peek (Space)</span>
            </button>

            {/* Export Dropdown */}
            <div ref={exportMenuRef} className="relative">
              <button
                type="button"
                onClick={() => setExportOpen((o) => !o)}
                aria-expanded={exportOpen}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] hover:bg-slate-50 dark:hover:bg-[#1a2030] text-xs font-semibold text-slate-800 dark:text-slate-100 whitespace-nowrap"
              >
                <Download className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Export</span>
              </button>

              {exportOpen && (
                <div className="absolute right-0 mt-1.5 w-52 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#151a27] shadow-xl py-1.5 z-30">
                  <button
                    type="button"
                    onClick={() => handleExport('cbz')}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <Download className="h-3.5 w-3.5 text-emerald-500" />
                    <span>Translated CBZ (.cbz)</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleExport('pdf')}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <Download className="h-3.5 w-3.5 text-amber-500" />
                    <span>Translated PDF (.pdf)</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleExport('raw_cbz')}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <ImageIcon className="h-3.5 w-3.5 text-indigo-500" />
                    <span>Raw Images CBZ (.cbz)</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleExport('json')}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <FileJson className="h-3.5 w-3.5 text-violet-500" />
                    <span>Bubbles & Translations JSON</span>
                  </button>
                  <div className="my-1 border-t border-slate-200 dark:border-[#23293a]" />
                  <button
                    type="button"
                    onClick={async () => {
                      setExportOpen(false);
                      if (!chapter) return;
                      try {
                        const res = await syncCaptureToDrive(chapter.folder, false);
                        onNotify(
                          res.ok ? 'Envoyé sur Google Drive' : 'Vérification OCR bloquée',
                          res.reason || (res.ok ? 'Remplacé sur Drive ✓' : 'Échec vérification'),
                          res.ok ? 'success' : 'warning'
                        );
                        await onRefreshCaptures();
                      } catch (err) {
                        onNotify('Erreur Drive', err instanceof Error ? err.message : 'Erreur', 'error');
                      }
                    }}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-sky-600 dark:text-sky-300 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>Envoyer Google Drive (OCR ✓)</span>
                  </button>
                  <button
                    type="button"
                    onClick={async () => {
                      setExportOpen(false);
                      if (!chapter) return;
                      try {
                        const res = await syncCaptureToDrive(chapter.folder, true);
                        onNotify(
                          res.ok ? 'Forcé sur Google Drive ✓' : 'Erreur Drive',
                          res.reason || 'Remplacé sur Drive',
                          res.ok ? 'success' : 'error'
                        );
                        await onRefreshCaptures();
                      } catch (err) {
                        onNotify('Erreur Drive', err instanceof Error ? err.message : 'Erreur', 'error');
                      }
                    }}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-amber-600 dark:text-amber-300 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <Sparkles className="h-3.5 w-3.5" />
                    <span>Force Drive (Remplacer)</span>
                  </button>
                </div>
              )}
            </div>
          </div>
        </div>
      </div>

      {/* Sticky Live Progress Bar (SSE) */}
      {activeJob && (
        <div
          data-testid="sse-progress-bar"
          className="sticky top-14 z-20 rounded-xl border border-indigo-500/30 bg-white/95 dark:bg-[#131722]/95 backdrop-blur-md px-4 py-3 shadow-lg space-y-2"
        >
          <div className="flex flex-wrap items-center justify-between gap-2 text-xs">
            <div className="flex items-center gap-2.5 min-w-0">
              <span className="font-bold text-indigo-600 dark:text-indigo-400 whitespace-nowrap">
                {activeJob.stage}
              </span>
              <span className="text-slate-600 dark:text-slate-300 truncate">{activeJob.message}</span>
            </div>

            <div className="flex items-center gap-3 shrink-0">
              <span className="font-mono-tabular font-bold text-slate-900 dark:text-white">
                {activeJob.pct}%
              </span>
              {activeJob.status === 'running' && (
                <>
                  <span className="text-slate-500 dark:text-slate-400 font-mono-tabular">
                    {formatEta(activeJob.eta_sec)}
                  </span>
                  <button
                    type="button"
                    onClick={onCancelJob}
                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-rose-600 hover:bg-rose-500 text-white text-[11px] font-semibold transition-colors whitespace-nowrap"
                  >
                    <Square className="h-3 w-3 fill-current" aria-hidden="true" />
                    <span>Annuler</span>
                  </button>
                </>
              )}
              {activeJob.status !== 'running' && (
                <button
                  type="button"
                  onClick={onDismissJob}
                  aria-label="Dismiss progress bar"
                  className="p-1 rounded hover:bg-slate-200 dark:hover:bg-[#1f263b] text-slate-500"
                >
                  <X className="h-3.5 w-3.5" />
                </button>
              )}
            </div>
          </div>

          <div className="h-2 w-full rounded-full bg-slate-200 dark:bg-[#1f263b] overflow-hidden">
            <div
              className={`h-full rounded-full transition-all duration-300 ${
                activeJob.status === 'error'
                  ? 'bg-rose-500'
                  : activeJob.status === 'cancelled'
                    ? 'bg-amber-500'
                    : activeJob.status === 'done'
                      ? 'bg-emerald-500'
                      : 'bg-gradient-to-r from-indigo-500 via-violet-500 to-emerald-400 animate-progress-shimmer'
              }`}
              style={{ width: `${Math.max(2, activeJob.pct)}%` }}
            />
          </div>
        </div>
      )}
      <ConfirmDialog
        open={confirmRepairOpen}
        title="Réparer les images et relancer Auto ?"
        description="Les images du chapitre seront re-téléchargées en place (cover.* préservée). Les traductions existantes seront réutilisées automatiquement, seules les nouvelles bulles seront traduites, et les bulles OCR manquées entre deux voisines seront récupérées."
        confirmLabel="Réparer & Lancer"
        variant="warning"
        onConfirm={() => {
          void handleConfirmRepair();
        }}
        onCancel={() => setConfirmRepairOpen(false)}
      />
    </>
  );
}
