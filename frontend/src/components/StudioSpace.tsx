import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  ArrowLeft,
  ArrowRight,
  BookOpen,
  Columns2,
  Download,
  Eye,
  FileJson,
  Grid2x2,
  HelpCircle,
  Image as ImageIcon,
  Languages,
  Layers,
  Maximize2,
  Pause,
  Play,
  ScanText,
  SlidersHorizontal,
  Sparkles,
  Square,
  Type,
  X,
  ZoomIn,
  ZoomOut,
} from 'lucide-react';
import type {
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  PendingGlossaryDraft,
  PipelineJobEvent,
  PipelineLang,
  StudioViewMode,
} from '../types/scanflow';
import { normalizePipelineLang, PIPELINE_LANG_OPTIONS, toPipelineLang } from '../utils/lang';
import {
  API_BASE,
  autoGenerateGlossary,
  cancelPipelineJob,
  confirmChapterRead,
  fetchActiveJobs,
  reTypesetSinglePage,
  saveBubbles,
  startPipelineJob,
  subscribeToPipelineJob,
  syncCaptureToDrive,
} from '../services/api';
import { formatEta, withCacheBuster } from '../utils/bubbleCanvas';
import { formatChapterLabel } from '../utils/grouping';
import { BubbleEditorView } from './BubbleEditorView';
import { SplitCurtainViewer } from './SplitCurtainViewer';

interface StudioSpaceProps {
  chapter: CaptureSummary | null;
  detail: CaptureDetail | null;
  loadingDetail: boolean;
  seriesChapters: CaptureSummary[];
  glossarySeriesList: string[];
  autoTriggerToken: number;
  initialViewMode?: StudioViewMode;
  onMarkChapterRead?: () => void;
  onUnsavedChangesChange?: (dirty: boolean) => void;
  onOpenGlossaryDraft?: (draft: PendingGlossaryDraft) => void;
  onUpdateDetail: (updater: (prev: CaptureDetail | null) => CaptureDetail | null) => void;
  onRefreshCaptures: () => Promise<void>;
  onSelectChapter: (chapter: CaptureSummary) => void;
  onBackToLibrary: () => void;
  onNotify: (title: string, description: string, variant?: 'info' | 'success' | 'warning' | 'error') => void;
  onLog: (source: string, message: string, level?: 'info' | 'success' | 'warn' | 'error') => void;
}

export function StudioSpace({
  chapter,
  detail,
  loadingDetail,
  seriesChapters,
  glossarySeriesList,
  autoTriggerToken,
  initialViewMode = 'webtoon',
  onMarkChapterRead,
  onUnsavedChangesChange,
  onOpenGlossaryDraft,
  onUpdateDetail,
  onRefreshCaptures,
  onSelectChapter,
  onBackToLibrary,
  onNotify,
  onLog,
}: StudioSpaceProps) {
  const savedPrefs = useMemo(() => {
    try {
      return JSON.parse(localStorage.getItem('scanflow_studio_prefs') || '{}') as Record<string, unknown>;
    } catch {
      return {};
    }
  }, []);

  const [viewMode, setViewMode] = useState<StudioViewMode>(initialViewMode);
  const [pipelineLang, setPipelineLang] = useState<PipelineLang>(normalizePipelineLang(savedPrefs.pipelineLang, 'auto'));
  const [selectedGlossary, setSelectedGlossary] = useState<string>('');
  const [autoGlossaryBusy, setAutoGlossaryBusy] = useState(false);
  const [smartStitch, setSmartStitch] = useState<boolean>(savedPrefs.smartStitch !== undefined ? Boolean(savedPrefs.smartStitch) : true);
  const [overwriteManualEdits, setOverwriteManualEdits] = useState<boolean>(false);
  const [editorFlaggedOnly, setEditorFlaggedOnly] = useState<boolean>(false);
  const [hasUnsavedEdits, setHasUnsavedEdits] = useState<boolean>(false);
  const [shortcutsOpen, setShortcutsOpen] = useState<boolean>(false);
  const [showArabic, setShowArabic] = useState<boolean>(savedPrefs.showArabic !== undefined ? Boolean(savedPrefs.showArabic) : true);
  const [peekingOriginal, setPeekingOriginal] = useState(false);

  // SSE job state
  const [activeJob, setActiveJob] = useState<PipelineJobEvent | null>(null);
  const unsubscribeRef = useRef<(() => void) | null>(null);
  const lastAutoTokenRef = useRef(0);

  // Sync initialViewMode when opening a chapter (e.g., Lecture by default vs Open in Studio)
  useEffect(() => {
    setViewMode(initialViewMode);
    setHasUnsavedEdits(false);
  }, [chapter?.folder, initialViewMode]);

  useEffect(() => {
    onUnsavedChangesChange?.(hasUnsavedEdits);
  }, [hasUnsavedEdits, onUnsavedChangesChange]);

  const confirmDiscardIfDirty = useCallback(
    (actionLabel = 'leave this view') => {
      if (!hasUnsavedEdits) return true;
      return window.confirm(`You have unsaved bubble edits. Discard them and ${actionLabel}?`);
    },
    [hasUnsavedEdits]
  );

  const { totalNeedsReview, firstFlaggedPageIdx, totalManualEdits } = useMemo(() => {
    const pages =
      detail && detail.translated_pages.length > 0
        ? detail.translated_pages
        : detail?.ocr_pages || [];
    let reviewCount = 0;
    let firstIdx = -1;
    let manualCount = 0;
    pages.forEach((p, idx) => {
      (p.bubbles || []).forEach((b) => {
        if (b.needs_review) {
          reviewCount += 1;
          if (firstIdx === -1) firstIdx = idx;
        }
        if (b.edited_by === 'user') {
          manualCount += 1;
        }
      });
    });
    return { totalNeedsReview: reviewCount, firstFlaggedPageIdx: firstIdx, totalManualEdits: manualCount };
  }, [detail]);

  // Restore saved Lecture scroll position (e.g. image 10) when entering Lecture mode
  useEffect(() => {
    if (viewMode !== 'lecture' || !chapter?.folder || !detail?.images?.length) return;
    const timer = setTimeout(() => {
      const el = scrollContainerRef.current;
      if (!el) return;
      try {
        const map = JSON.parse(localStorage.getItem('scanflow_lecture_progress') || '{}') as Record<string, number>;
        const savedTop = map[chapter.folder];
        if (typeof savedTop === 'number' && savedTop > 0) {
          el.scrollTop = savedTop;
        } else {
          el.scrollTop = 0;
        }
      } catch {
        // ignore
      }
    }, 120);
    return () => clearTimeout(timer);
  }, [viewMode, chapter?.folder, detail?.images?.length]);

  // Webtoon & Lecture comfort controls (persisted in localStorage)
  const [readingWidthPct, setReadingWidthPct] = useState<number>(typeof savedPrefs.readingWidthPct === 'number' ? savedPrefs.readingWidthPct : 68);
  const [gapless, setGapless] = useState<boolean>(savedPrefs.gapless !== undefined ? Boolean(savedPrefs.gapless) : true);
  const [autoScroll, setAutoScroll] = useState(false);
  const [autoScrollSpeed, setAutoScrollSpeed] = useState<number>(typeof savedPrefs.autoScrollSpeed === 'number' ? savedPrefs.autoScrollSpeed : 2);
  const [readerBg, setReaderBg] = useState<'oled' | 'slate' | 'warm'>(
    (savedPrefs.readerBg as 'oled' | 'slate' | 'warm') || 'oled'
  );
  const [readerBrightness, setReaderBrightness] = useState<number>(
    typeof savedPrefs.readerBrightness === 'number' ? savedPrefs.readerBrightness : 100
  );
  const [lectureHudPinned, setLectureHudPinned] = useState<boolean>(false);
  const [curtainPages, setCurtainPages] = useState<Record<number, boolean>>({});

  useEffect(() => {
    try {
      localStorage.setItem(
        'scanflow_studio_prefs',
        JSON.stringify({
          pipelineLang,
          smartStitch,
          showArabic,
          readingWidthPct,
          gapless,
          autoScrollSpeed,
          readerBg,
          readerBrightness,
        })
      );
    } catch {
      // ignore quota errors
    }
  }, [pipelineLang, smartStitch, showArabic, readingWidthPct, gapless, autoScrollSpeed, readerBg, readerBrightness]);

  // Single-page & editor page cursor
  const [activePageIdx, setActivePageIdx] = useState(0);
  const [singleZoom, setSingleZoom] = useState(100);
  const [singleFit, setSingleFit] = useState<'width' | 'height'>('width');
  const [singleCurtain, setSingleCurtain] = useState(false);

  // Grid overview controls
  const [selectedGridPages, setSelectedGridPages] = useState<number[]>([]);
  const [hideSmallAds, setHideSmallAds] = useState(false);
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null);

  // Export menu
  const [exportOpen, setExportOpen] = useState(false);
  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const nextChapterRef = useRef<CaptureSummary | null>(null);
  const prevChapterRef = useRef<CaptureSummary | null>(null);
  const [readProgress, setReadProgress] = useState(0);

  // Sync glossary selector when chapter changes
  useEffect(() => {
    if (chapter?.series && glossarySeriesList.includes(chapter.series)) {
      setSelectedGlossary(chapter.series);
    } else if (glossarySeriesList.length > 0 && !selectedGlossary) {
      setSelectedGlossary(glossarySeriesList[0]);
    }
    setActivePageIdx(0);
    setSelectedGridPages([]);
    setCurtainPages({});
    setAutoScroll(false);
  }, [chapter?.folder, chapter?.series, glossarySeriesList]);

  // Cleanup SSE subscription on unmount
  useEffect(() => {
    return () => {
      unsubscribeRef.current?.();
    };
  }, []);

  // Keyboard shortcuts: Hold Space to peek Original; Left/Right arrows in Single-Page mode
  useEffect(() => {
    const isTypingTarget = (target: EventTarget | null) => {
      if (!(target instanceof HTMLElement)) return false;
      const tag = target.tagName;
      return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
    };

    const onKeyDown = (e: KeyboardEvent) => {
      if (isTypingTarget(e.target)) return;
      if (e.key === '?') {
        e.preventDefault();
        setShortcutsOpen((v) => !v);
        return;
      }
      if (e.key === 'Escape' && shortcutsOpen) {
        setShortcutsOpen(false);
        return;
      }
      if (e.code === 'Space') {
        e.preventDefault();
        setPeekingOriginal(true);
      } else if (e.key === 'Escape' && viewMode === 'lecture') {
        setAutoScroll(false);
        if (initialViewMode === 'lecture') {
          onBackToLibrary();
        } else {
          setViewMode('webtoon');
        }
      } else if ((viewMode === 'lecture' || viewMode === 'webtoon') && scrollContainerRef.current) {
        const el = scrollContainerRef.current;
        const k = e.key.toLowerCase();
        if (k === 'j' || e.key === 'ArrowDown' || e.key === 'PageDown') {
          e.preventDefault();
          el.scrollBy({ top: el.clientHeight * 0.85, behavior: 'smooth' });
        } else if (k === 'k' || e.key === 'ArrowUp' || e.key === 'PageUp') {
          e.preventDefault();
          el.scrollBy({ top: -el.clientHeight * 0.85, behavior: 'smooth' });
        } else if (k === 'a') {
          setShowArabic((v) => !v);
        } else if (k === 's') {
          setAutoScroll((v) => !v);
        } else if (k === 'f') {
          if (document.fullscreenElement) document.exitFullscreen().catch(() => {});
          else el.requestFullscreen?.().catch(() => {});
        } else if (k === 'n' && nextChapterRef.current) {
          if (!confirmDiscardIfDirty('switch chapters')) return;
          if (chapter?.folder) confirmChapterRead(chapter.folder, false);
          onSelectChapter(nextChapterRef.current);
        } else if (k === 'p' && prevChapterRef.current) {
          if (!confirmDiscardIfDirty('switch chapters')) return;
          onSelectChapter(prevChapterRef.current);
        } else if (e.key === '+' || e.key === '=') {
          setReadingWidthPct((w) => Math.min(100, w + 5));
        } else if (e.key === '-') {
          setReadingWidthPct((w) => Math.max(25, w - 5));
        }
      } else if (viewMode === 'single' && detail) {
        if (e.key === 'ArrowRight') {
          setActivePageIdx((p) => Math.min(detail.images.length - 1, p + 1));
        } else if (e.key === 'ArrowLeft') {
          setActivePageIdx((p) => Math.max(0, p - 1));
        }
      } else if (e.key === 'Escape' && lightboxIdx !== null) {
        setLightboxIdx(null);
      }
    };

    const onKeyUp = (e: KeyboardEvent) => {
      if (e.code === 'Space') {
        setPeekingOriginal(false);
      }
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
    };
  }, [detail, lightboxIdx, viewMode, shortcutsOpen, confirmDiscardIfDirty, initialViewMode, onBackToLibrary, onSelectChapter, chapter?.folder]);

  // Smooth Webtoon Auto-Scroll loop
  useEffect(() => {
    if (!autoScroll || (viewMode !== 'webtoon' && viewMode !== 'lecture')) return;
    let rafId = 0;
    const step = () => {
      const target = scrollContainerRef.current;
      if (target) {
        target.scrollTop += autoScrollSpeed * 0.9;
      } else {
        window.scrollBy(0, autoScrollSpeed * 0.9);
      }
      rafId = requestAnimationFrame(step);
    };
    rafId = requestAnimationFrame(step);
    return () => cancelAnimationFrame(rafId);
  }, [autoScroll, autoScrollSpeed, viewMode]);

  const runPipeline = useCallback(
    async (opts: { run_ocr: boolean; run_translate: boolean; run_typeset: boolean; resume?: boolean; label: string }) => {
      if (!chapter) return;
      if (!confirmDiscardIfDirty(`run ${opts.label}`)) return;
      unsubscribeRef.current?.();

      const req = {
        folder: chapter.folder,
        lang: pipelineLang,
        series: selectedGlossary || chapter.series || null,
        auto_stitch: smartStitch,
        run_ocr: opts.run_ocr,
        run_translate: opts.run_translate,
        run_typeset: opts.run_typeset,
        stream_pages: true,
        resume: Boolean(opts.resume),
        ctx_window: 1,
        workers: 4,
        overwrite_manual_edits: overwriteManualEdits,
      };

      try {
        onLog('Pipeline', `Démarrage ${opts.label} sur ${chapter.folder}...`, 'info');
        const started = await startPipelineJob(req);

        setActiveJob({
          job_id: started.job_id,
          folder: chapter.folder,
          status: 'running',
          stage: opts.label,
          message: 'Initialisation du pipeline...',
          current: 0,
          total: detail?.images.length || chapter.image_count,
          pct: 2,
          elapsed_sec: 0,
          eta_sec: null,
          completed_pages: [],
        });

        unsubscribeRef.current = subscribeToPipelineJob(
          started.job_id,
          req,
          (event) => {
            setActiveJob(event);

            // Live page-by-page DOM swap as completed_pages grows without losing scroll position
            if (event.completed_pages && event.completed_pages.length > 0) {
              const stamp = Date.now();
              onUpdateDetail((prev) => {
                if (!prev || prev.folder !== event.folder) return prev;
                const nextImages = [...(prev.images || [])];
                const nextTranslated = [...(prev.translated_pages || [])];
                for (const cp of event.completed_pages) {
                  if (nextImages[cp.page_idx]) {
                    nextImages[cp.page_idx] = {
                      ...nextImages[cp.page_idx],
                      translated_url: opts.run_typeset
                        ? withCacheBuster(cp.url, stamp)
                        : nextImages[cp.page_idx].translated_url,
                    };
                  }
                  if (cp.bubbles && nextTranslated[cp.page_idx]) {
                    nextTranslated[cp.page_idx] = {
                      ...nextTranslated[cp.page_idx],
                      bubbles: cp.bubbles,
                    };
                  }
                }
                return { ...prev, images: nextImages, translated_pages: nextTranslated };
              });
              if (opts.run_typeset) {
                setShowArabic(true);
              }
            }

            if (event.status === 'done') {
              onLog('Pipeline', `${opts.label} terminé en ${event.elapsed_sec}s.`, 'success');
              onNotify(`${opts.label} terminé`, event.message, 'success');
              onRefreshCaptures();
            } else if (event.status === 'cancelled') {
              onLog('Pipeline', `${opts.label} annulé.`, 'warn');
              onNotify('Pipeline annulé', 'Le traitement en cours a été arrêté.', 'warning');
            } else if (event.status === 'error') {
              onLog('Pipeline', `Erreur: ${event.error || event.message}`, 'error');
              onNotify('Pipeline error', event.error || event.message, 'error');
            }
          },
          (errMsg) => {
            onNotify('Stream error', errMsg, 'error');
            setActiveJob((prev) => (prev ? { ...prev, status: 'error', message: errMsg } : null));
          }
        );
      } catch (err) {
        onNotify('Failed to start pipeline', err instanceof Error ? err.message : 'Unknown error', 'error');
      }
    },
    [chapter, confirmDiscardIfDirty, detail?.images.length, onLog, onNotify, onRefreshCaptures, onUpdateDetail, overwriteManualEdits, pipelineLang, selectedGlossary, smartStitch]
  );

  // Handle "Auto All" one-click trigger coming from Library or Command Palette
  useEffect(() => {
    if (autoTriggerToken > 0 && autoTriggerToken !== lastAutoTokenRef.current && chapter && detail) {
      lastAutoTokenRef.current = autoTriggerToken;
      runPipeline({ run_ocr: true, run_translate: true, run_typeset: true, label: 'Auto All' });
    }
  }, [autoTriggerToken, chapter, detail, runPipeline]);

  // Re-attach to any running background Auto All job when returning to this chapter or refreshing
  useEffect(() => {
    if (!chapter?.folder) return;
    let cancelled = false;
    fetchActiveJobs(chapter.folder).then((jobs) => {
      if (cancelled || !jobs || jobs.length === 0) return;
      const running = jobs[0];
      unsubscribeRef.current?.();
      setActiveJob(running);
      const dummyReq = {
        folder: chapter.folder,
        lang: pipelineLang,
        series: selectedGlossary || chapter.series || null,
        auto_stitch: smartStitch,
        run_ocr: true,
        run_translate: true,
        run_typeset: true,
        stream_pages: true,
      };
      unsubscribeRef.current = subscribeToPipelineJob(
        running.job_id,
        dummyReq,
        (event) => {
          setActiveJob(event);
          if (event.completed_pages && event.completed_pages.length > 0) {
            const stamp = Date.now();
            onUpdateDetail((prev) => {
              if (!prev || prev.folder !== event.folder) return prev;
              const nextImages = [...(prev.images || [])];
              for (const cp of event.completed_pages) {
                if (nextImages[cp.page_idx]) {
                  nextImages[cp.page_idx] = {
                    ...nextImages[cp.page_idx],
                    translated_url: withCacheBuster(cp.url, stamp),
                  };
                }
              }
              return { ...prev, images: nextImages };
            });
            setShowArabic(true);
          }
          if (event.status === 'done') {
            onNotify('Auto All terminé', event.message, 'success');
            onRefreshCaptures();
          }
        },
        () => {}
      );
    });
    return () => {
      cancelled = true;
    };
  }, [chapter?.folder]);

  const handleCancelJob = async () => {
    if (!activeJob) return;
    const jobId = activeJob.job_id;
    unsubscribeRef.current?.();
    unsubscribeRef.current = null;
    setActiveJob((prev) =>
      prev ? { ...prev, status: 'cancelled', message: 'Annulé par l’utilisateur.' } : null
    );
    try {
      await cancelPipelineJob(jobId);
    } catch {
      // Backend may already have stopped
    }
    onLog('Pipeline', 'Traitement annulé par l’utilisateur.', 'warn');
  };

  const handleSaveAndReTypesetPage = async (pages: CapturePageData[], pageIdx: number) => {
    if (!chapter) return;
    await saveBubbles(chapter.folder, pages);
    const res = await reTypesetSinglePage(chapter.folder, pageIdx);
    const rendered = res.rendered[0];
    const stamp = Date.now();
    onUpdateDetail((prev) => {
      if (!prev) return prev;
      const nextImages = prev.images.map((img, idx) =>
        idx === pageIdx && rendered
          ? { ...img, translated_url: withCacheBuster(rendered.url, stamp) }
          : img
      );
      return {
        ...prev,
        images: nextImages,
        ocr_pages: pages,
        translated_pages: pages,
      };
    });
    setShowArabic(true);
    onLog(
      'Typeset',
      `Page ${pageIdx + 1} re-rendue en ${rendered?.time_sec ?? 0.22}s (cache-bust ?t=${stamp}).`,
      'success'
    );
    onNotify(
      'Page Re-Typeset',
      `Page ${pageIdx + 1} updated in ${rendered?.time_sec ?? 0.22}s.`,
      'success'
    );
    await onRefreshCaptures();
  };

  const handleExport = (kind: 'cbz' | 'raw' | 'json') => {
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
      URL.revokeObjectURL(url);
      onNotify('Exported JSON', `${detail.folder}_bubbles.json downloaded.`, 'success');
      return;
    }

    const mode = kind === 'cbz' ? 'translated' : 'raw';
    const dlUrl = `${API_BASE}/api/series/export-zip?folders=${encodeURIComponent(chapter.folder)}&series=${encodeURIComponent(chapter.title)}&mode=${mode}`;
    const a = document.createElement('a');
    a.href = dlUrl;
    a.download = `${chapter.folder}_${mode}.zip`;
    a.click();
    onLog('Export', `Téléchargement archive ${kind === 'cbz' ? 'Translated ZIP' : 'Raw Images ZIP'} pour ${chapter.folder}`, 'success');
    onNotify(
      kind === 'cbz' ? 'Export Traduit lancé' : 'Export Raw lancé',
      `${detail.images.length} pages en cours de téléchargement.`,
      'success'
    );
  };

  // Prev/Next chapter navigation within the same series
  const { prevChapter, nextChapter } = useMemo(() => {
    if (!chapter || seriesChapters.length <= 1) return { prevChapter: null, nextChapter: null };
    const idx = seriesChapters.findIndex((c) => c.folder === chapter.folder);
    if (idx === -1) return { prevChapter: null, nextChapter: null };
    // seriesChapters is sorted newest -> oldest
    return {
      nextChapter: idx > 0 ? seriesChapters[idx - 1] : null,
      prevChapter: idx < seriesChapters.length - 1 ? seriesChapters[idx + 1] : null,
    };
  }, [chapter, seriesChapters]);
  nextChapterRef.current = nextChapter;
  prevChapterRef.current = prevChapter;

  if (!chapter) {
    return (
      <div className="rounded-xl border border-dashed border-slate-300 dark:border-[#23293a] bg-white/60 dark:bg-[#131722]/60 py-20 px-6 text-center">
        <Layers className="h-10 w-10 mx-auto text-indigo-500/70 mb-3" aria-hidden="true" />
        <h1 className="text-lg font-bold text-slate-900 dark:text-white">No Chapter Selected</h1>
        <p className="text-xs text-slate-500 dark:text-slate-400 mt-1 max-w-md mx-auto">
          Open any chapter from your Manhwa Library to start reading, running Auto All Arabic translation, or editing OCR bubbles.
        </p>
        <button
          type="button"
          onClick={onBackToLibrary}
          className="mt-5 inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
        >
          <ArrowLeft className="h-3.5 w-3.5" />
          <span>Go to Library</span>
        </button>
      </div>
    );
  }

  const effectiveArabic = showArabic && !peekingOriginal;

  return (
    <div className="space-y-4">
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
              <div className="text-[11px] font-medium text-slate-500 dark:text-slate-400 truncate">
                {chapter.series} · {formatChapterLabel(chapter)}
              </div>
              <h1 className="text-sm font-bold text-slate-900 dark:text-white truncate max-w-xs sm:max-w-md">
                {chapter.title}
              </h1>
            </div>
          </div>

          {/* 4 Seamless View Mode Tabs */}
          <div
            role="tablist"
            aria-label="Studio view modes"
            className="inline-flex items-center p-1 rounded-lg bg-slate-100 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a]"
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
                  onClick={() => {
                    if (viewMode === 'editor' && m.id !== 'editor' && !confirmDiscardIfDirty('switch view modes')) {
                      return;
                    }
                    setViewMode(m.id);
                  }}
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
              onChange={(e) => setPipelineLang(e.target.value as PipelineLang)}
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
              onChange={(e) => setSelectedGlossary(e.target.value)}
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
                  setSelectedGlossary(res.series);
                  if (res.added <= 0) {
                    onNotify('Auto Glossary', 'Aucun nouveau terme détecté à proposer pour ce chapitre.', 'info');
                  } else {
                    onLog('Glossary', `Draft LLM prêt: ${res.added} terme(s) pour "${res.series}".`, 'info');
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
                  onNotify('Auto Glossary Error', err instanceof Error ? err.message : 'Erreur LLM', 'error');
                } finally {
                  setAutoGlossaryBusy(false);
                }
              }}
              title="Extraire automatiquement le glossaire avec LLM (llama-server)"
              className="inline-flex items-center gap-1 px-2.5 py-1.5 text-xs font-medium rounded-lg border border-indigo-500/30 bg-indigo-500/10 text-indigo-600 dark:text-indigo-300 hover:bg-indigo-500/20 disabled:opacity-50 transition-colors whitespace-nowrap"
            >
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              <span>{autoGlossaryBusy ? 'LLM...' : 'Auto Glossary'}</span>
            </button>

            <label className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs font-medium text-slate-700 dark:text-slate-300 cursor-pointer select-none whitespace-nowrap">
              <input
                type="checkbox"
                checked={smartStitch}
                onChange={(e) => setSmartStitch(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-indigo-600 focus:ring-indigo-500"
              />
              <span>Smart Stitch</span>
            </label>

            <label
              title="By default, bubbles edited by you are preserved when re-running OCR or Translate."
              className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] bg-slate-50 dark:bg-[#0b0d14] text-xs font-medium text-slate-700 dark:text-slate-300 cursor-pointer select-none whitespace-nowrap"
            >
              <input
                type="checkbox"
                checked={overwriteManualEdits}
                onChange={(e) => setOverwriteManualEdits(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-amber-600 focus:ring-amber-500"
              />
              <span>
                Overwrite manual{totalManualEdits > 0 ? ` (${totalManualEdits})` : ''}
              </span>
            </label>

            {detail && (detail.translated_pages.length > 0 || detail.ocr_pages.length > 0) && (
              <button
                type="button"
                onClick={() => {
                  if (firstFlaggedPageIdx >= 0) {
                    setActivePageIdx(firstFlaggedPageIdx);
                    setEditorFlaggedOnly(true);
                  }
                  setViewMode('editor');
                }}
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

            {hasUnsavedEdits && (
              <span className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-amber-500/50 bg-amber-500/15 text-amber-700 dark:text-amber-300 text-xs font-semibold animate-pulse whitespace-nowrap">
                Unsaved changes
              </span>
            )}

            <button
              type="button"
              onClick={() => setShortcutsOpen(true)}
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
              onClick={() =>
                runPipeline({ run_ocr: true, run_translate: true, run_typeset: true, label: 'Auto All' })
              }
              className="inline-flex items-center gap-1.5 px-3.5 py-1.5 rounded-lg bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-xs font-bold shadow-md shadow-indigo-500/25 disabled:opacity-50 transition-all whitespace-nowrap"
            >
              <Sparkles className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Auto All</span>
            </button>

            <button
              type="button"
              disabled={activeJob?.status === 'running'}
              onClick={() =>
                runPipeline({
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

            <div className="inline-flex items-center rounded-lg border border-slate-200 dark:border-[#23293a] overflow-hidden">
              <button
                type="button"
                disabled={activeJob?.status === 'running'}
                onClick={() =>
                  runPipeline({ run_ocr: true, run_translate: false, run_typeset: false, label: 'OCR' })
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
                  runPipeline({ run_ocr: false, run_translate: true, run_typeset: false, label: 'Translate (AR)' })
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
                  runPipeline({ run_ocr: false, run_translate: false, run_typeset: true, label: 'Typeset (AR)' })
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
                onClick={() => setShowArabic(false)}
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
                onClick={() => setShowArabic(true)}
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
              onPointerDown={() => setPeekingOriginal(true)}
              onPointerUp={() => setPeekingOriginal(false)}
              onPointerLeave={() => setPeekingOriginal(false)}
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
            <div className="relative">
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
                    <span>Translated ZIP / CBZ</span>
                  </button>
                  <button
                    type="button"
                    onClick={() => handleExport('raw')}
                    className="w-full px-3.5 py-2 text-left text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1f263b] flex items-center gap-2"
                  >
                    <ImageIcon className="h-3.5 w-3.5 text-indigo-500" />
                    <span>Raw Images ZIP</span>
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
                    onClick={handleCancelJob}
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
                  onClick={() => setActiveJob(null)}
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

      {/* Main Content Area by View Mode */}
      {loadingDetail || !detail ? (
        <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-16 text-center text-xs text-slate-500 dark:text-slate-400">
          Loading chapter pages & OCR bubbles...
        </div>
      ) : viewMode === 'lecture' ? (
        /* Pure Distraction-Free Lecture Mode: Eye-Care Themes, Brightness, Auto-Hide HUD & Live Turbo AR */
        <div
          ref={scrollContainerRef}
          onScroll={(e) => {
            if (!chapter?.folder) return;
            const el = e.currentTarget;
            const maxScroll = Math.max(1, el.scrollHeight - el.clientHeight);
            const pct = Math.min(100, Math.round((el.scrollTop / maxScroll) * 100));
            setReadProgress(pct);
            try {
              const map = JSON.parse(localStorage.getItem('scanflow_lecture_progress') || '{}') as Record<string, number>;
              map[chapter.folder] = Math.round(el.scrollTop);
              localStorage.setItem('scanflow_lecture_progress', JSON.stringify(map));
              const recent = JSON.parse(localStorage.getItem('scanflow_recent_reads') || '[]') as Array<{
                folder: string;
                pct: number;
                updatedAt: number;
              }>;
              const nextRecent = [
                { folder: chapter.folder, pct, updatedAt: Date.now() },
                ...recent.filter((r) => r.folder !== chapter.folder),
              ].slice(0, 12);
              localStorage.setItem('scanflow_recent_reads', JSON.stringify(nextRecent));
            } catch {
              // ignore
            }
            // Count as read ONLY when user reaches the end of all images in Lecture mode
            if (el.scrollHeight > el.clientHeight + 80 && el.scrollTop + el.clientHeight >= el.scrollHeight - 120) {
              onMarkChapterRead?.();
              confirmChapterRead(chapter.folder, true);
            }
          }}
          className={`fixed inset-0 z-50 overflow-y-auto transition-colors duration-200 ${
            readerBg === 'warm'
              ? 'bg-[#17130f]'
              : readerBg === 'slate'
                ? 'bg-[#0c0f17]'
                : 'bg-black'
          }`}
        >
          <div className="fixed top-0 left-0 right-0 h-0.5 z-30 bg-white/5 pointer-events-none">
            <div className="h-full bg-indigo-500 transition-[width] duration-150" style={{ width: `${readProgress}%` }} />
          </div>
          <div
            className={`sticky top-0 z-20 flex flex-wrap items-center justify-between gap-2.5 px-4 py-2 bg-black/85 backdrop-blur-md border-b border-white/10 transition-opacity duration-200 ${
              lectureHudPinned || activeJob?.status === 'running'
                ? 'opacity-100'
                : 'opacity-10 hover:opacity-100 focus-within:opacity-100'
            }`}
          >
            <div className="flex items-center gap-2">
              <button
                type="button"
                onClick={() => {
                  setAutoScroll(false);
                  if (initialViewMode === 'lecture') {
                    onBackToLibrary();
                  } else {
                    setViewMode('webtoon');
                  }
                }}
                className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-white text-xs font-semibold"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                <span>Quitter</span>
              </button>
              <span className="hidden lg:inline text-xs font-semibold text-slate-300 truncate max-w-[180px]">
                {chapter.title}
              </span>
              <span className="px-2 py-0.5 rounded bg-white/10 font-mono-tabular text-[11px] text-slate-300">
                {readProgress}%
              </span>
            </div>

            {/* Width + Eye-Care Bg + Brightness + Auto-Scroll + AR/Original + Live Turbo AR */}
            <div className="flex flex-wrap items-center gap-2.5 text-xs text-slate-200">
              <label className="inline-flex items-center gap-1.5" title="Largeur des images (+/-)">
                <SlidersHorizontal className="h-3.5 w-3.5 text-slate-400" />
                <input
                  type="range"
                  min={25}
                  max={100}
                  value={readingWidthPct}
                  onChange={(e) => setReadingWidthPct(Number(e.target.value))}
                  className="w-20 accent-indigo-500"
                />
                <span className="font-mono-tabular text-[11px] w-8">{readingWidthPct}%</span>
              </label>

              <label className="inline-flex items-center gap-1" title="Luminosité Confort Nuit">
                <span className="text-[11px] text-slate-400">☀</span>
                <input
                  type="range"
                  min={60}
                  max={100}
                  value={readerBrightness}
                  onChange={(e) => setReaderBrightness(Number(e.target.value))}
                  className="w-14 accent-amber-400"
                />
              </label>

              <div className="inline-flex items-center rounded-md bg-white/10 p-0.5" title="Ambiance de lecture">
                {([
                  { id: 'oled', label: 'OLED' },
                  { id: 'slate', label: 'Nuit' },
                  { id: 'warm', label: 'Chaud' },
                ] as const).map((bg) => (
                  <button
                    key={bg.id}
                    type="button"
                    onClick={() => setReaderBg(bg.id)}
                    className={`px-2 py-0.5 rounded text-[10px] font-semibold transition-colors ${
                      readerBg === bg.id ? 'bg-indigo-600 text-white' : 'text-slate-300 hover:text-white'
                    }`}
                  >
                    {bg.label}
                  </button>
                ))}
              </div>

              <button
                type="button"
                onClick={() => setAutoScroll((v) => !v)}
                className={`inline-flex items-center gap-1 px-2.5 py-1 rounded-md text-xs font-semibold transition-colors ${
                  autoScroll
                    ? 'bg-emerald-600 text-white'
                    : 'bg-white/10 hover:bg-white/20 text-slate-200'
                }`}
              >
                {autoScroll ? <Pause className="h-3.5 w-3.5" /> : <Play className="h-3.5 w-3.5" />}
                <span className="hidden sm:inline">Scroll</span>
              </button>

              {autoScroll && (
                <input
                  type="range"
                  min={1}
                  max={8}
                  value={autoScrollSpeed}
                  onChange={(e) => setAutoScrollSpeed(Number(e.target.value))}
                  aria-label="Vitesse Auto-Scroll"
                  className="w-14 accent-emerald-500"
                />
              )}

              <button
                type="button"
                onClick={() => setShowArabic((v) => !v)}
                className="px-2.5 py-1 rounded-md bg-emerald-600/85 hover:bg-emerald-500 text-white font-semibold"
              >
                {showArabic ? 'AR' : 'RAW'}
              </button>

              {!chapter.has_typeset && activeJob?.status !== 'running' && (
                <button
                  type="button"
                  onClick={() =>
                    runPipeline({ run_ocr: true, run_translate: true, run_typeset: true, resume: true, label: 'Turbo AR' })
                  }
                  className="inline-flex items-center gap-1 px-2.5 py-1 rounded-md bg-gradient-to-r from-indigo-600 to-violet-600 hover:from-indigo-500 hover:to-violet-500 text-white text-xs font-bold"
                >
                  <Sparkles className="h-3 w-3" />
                  <span>Turbo AR</span>
                </button>
              )}
              {activeJob?.status === 'running' && (
                <span className="px-2 py-1 rounded-md bg-indigo-500/25 text-indigo-200 font-mono-tabular text-[11px] font-semibold">
                  AR {activeJob.pct}%
                </span>
              )}
            </div>

            <div className="flex items-center gap-1.5">
              {prevChapter && (
                <button
                  type="button"
                  onClick={() => onSelectChapter(prevChapter)}
                  className="px-2.5 py-1.5 rounded-lg bg-white/10 hover:bg-white/20 text-white text-xs font-semibold"
                >
                  ← Préc.
                </button>
              )}
              {nextChapter && (
                <button
                  type="button"
                  onClick={() => {
                    confirmChapterRead(chapter.folder, false);
                    onSelectChapter(nextChapter);
                  }}
                  className="px-2.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold"
                >
                  Suiv. →
                </button>
              )}
            </div>
          </div>
          <div
            onClick={() => setLectureHudPinned((v) => !v)}
            className="mx-auto flex flex-col items-center pb-20 transition-[width] duration-150 cursor-pointer"
            style={{
              width: `${readingWidthPct}%`,
              maxWidth: '100%',
              filter: `${readerBrightness < 100 ? `brightness(${readerBrightness}%)` : ''} ${readerBg === 'warm' ? 'sepia(12%)' : ''}`.trim() || undefined,
            }}
          >
            {detail.images.map((img, idx) => {
              const displaySrc = effectiveArabic && img.translated_url ? img.translated_url : img.url;
              return (
                <img
                  key={`${img.filename}-${idx}`}
                  src={displaySrc}
                  alt={`Page ${idx + 1}`}
                  loading={idx < 4 ? 'eager' : 'lazy'}
                  decoding="async"
                  className="w-full block select-none"
                />
              );
            })}
            <div className="w-full py-10 flex flex-col items-center gap-3 text-slate-300">
              <span className="text-xs">Fin du chapitre · {chapter.title}</span>
              {nextChapter ? (
                <button
                  type="button"
                  onClick={(e) => {
                    e.stopPropagation();
                    confirmChapterRead(chapter.folder, false);
                    onSelectChapter(nextChapter);
                  }}
                  className="px-5 py-2.5 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white text-sm font-semibold"
                >
                  Chapitre suivant → ({formatChapterLabel(nextChapter)})
                </button>
              ) : (
                <span className="text-[11px] text-slate-500">Dernier chapitre disponible</span>
              )}
              <span className="text-[10px] text-slate-500">
                Raccourcis: J/K défiler · A arabe/original · S auto-scroll · F plein écran · N/P chapitre · +/- taille
              </span>
            </div>
          </div>
        </div>
      ) : viewMode === 'webtoon' ? (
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
                  onChange={(e) => setReadingWidthPct(Number(e.target.value))}
                  aria-label="Reading width percentage"
                  className="w-24 accent-indigo-600"
                />
                <span className="font-mono-tabular w-9 text-right">{readingWidthPct}%</span>
              </label>

              <button
                type="button"
                onClick={() => setGapless((g) => !g)}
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
                onClick={() => setAutoScroll((a) => !a)}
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
                  onChange={(e) => setAutoScrollSpeed(Number(e.target.value))}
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
                        onClick={() => {
                          setActivePageIdx(idx);
                          setViewMode('editor');
                        }}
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
      ) : viewMode === 'editor' ? (
        /* Mode 2: Interactive Bubble Editor (Split Screen) */
        <BubbleEditorView
          detail={detail}
          activePageIdx={activePageIdx}
          onChangePageIdx={setActivePageIdx}
          showArabic={effectiveArabic}
          flaggedOnly={editorFlaggedOnly}
          onFlaggedOnlyChange={setEditorFlaggedOnly}
          onDirtyChange={setHasUnsavedEdits}
          onSaveAndReTypeset={handleSaveAndReTypesetPage}
        />
      ) : viewMode === 'grid' ? (
        /* Mode 3: Grid Overview */
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
            <div className="flex items-center gap-3">
              <span className="font-semibold text-slate-800 dark:text-slate-200 font-mono-tabular">
                {selectedGridPages.length} / {detail.images.length} selected
              </span>
              <button
                type="button"
                onClick={() =>
                  setSelectedGridPages(
                    selectedGridPages.length === detail.images.length
                      ? []
                      : detail.images.map((_, i) => i)
                  )
                }
                className="text-indigo-600 dark:text-indigo-400 font-semibold hover:underline"
              >
                {selectedGridPages.length === detail.images.length ? 'Clear' : 'Select All'}
              </button>
            </div>

            <label className="inline-flex items-center gap-2 text-slate-600 dark:text-slate-300 cursor-pointer">
              <input
                type="checkbox"
                checked={hideSmallAds}
                onChange={(e) => setHideSmallAds(e.target.checked)}
                className="h-3.5 w-3.5 rounded text-indigo-600"
              />
              <span>Filter small icons / ads (&lt;250px)</span>
            </label>
          </div>

          <div className="grid grid-cols-2 sm:grid-cols-3 md:grid-cols-4 lg:grid-cols-5 gap-4">
            {detail.images.map((img, idx) => {
              if (hideSmallAds && (img.isSmallAd || (img.height && img.height < 250))) return null;
              const isSelected = selectedGridPages.includes(idx);
              const src = effectiveArabic && img.translated_url ? img.translated_url : img.url;
              return (
                <div
                  key={`${img.filename}-${idx}`}
                  className={`rounded-xl border overflow-hidden bg-white dark:bg-[#131722] transition-all ${
                    isSelected
                      ? 'border-indigo-500 ring-2 ring-indigo-500/30'
                      : 'border-slate-200 dark:border-[#23293a]'
                  }`}
                >
                  <div className="relative aspect-[3/4] bg-slate-100 dark:bg-[#0b0d14] overflow-hidden">
                    <img
                      src={src}
                      alt={`Page ${idx + 1}`}
                      referrerPolicy="no-referrer"
                      className="w-full h-full object-cover"
                    />
                    <button
                      type="button"
                      onClick={() => setLightboxIdx(idx)}
                      aria-label={`Zoom page ${idx + 1}`}
                      className="absolute bottom-2 right-2 p-1.5 rounded-lg bg-black/70 text-white hover:bg-indigo-600 transition-colors"
                    >
                      <Maximize2 className="h-3.5 w-3.5" />
                    </button>
                  </div>

                  <div className="px-3 py-2 flex items-center justify-between gap-2 text-xs">
                    <label className="inline-flex items-center gap-2 cursor-pointer">
                      <input
                        type="checkbox"
                        checked={isSelected}
                        onChange={() =>
                          setSelectedGridPages((prev) =>
                            prev.includes(idx) ? prev.filter((p) => p !== idx) : [...prev, idx]
                          )
                        }
                        className="h-3.5 w-3.5 rounded text-indigo-600"
                      />
                      <span className="font-mono-tabular font-semibold text-slate-800 dark:text-slate-200">
                        Page {idx + 1}
                      </span>
                    </label>
                    <button
                      type="button"
                      onClick={() => {
                        setActivePageIdx(idx);
                        setViewMode('editor');
                      }}
                      className="text-[11px] font-semibold text-indigo-600 dark:text-indigo-400 hover:underline"
                    >
                      Edit
                    </button>
                  </div>
                </div>
              );
            })}
          </div>

          {/* Lightbox Zoom Modal */}
          {lightboxIdx !== null && detail.images[lightboxIdx] && (
            <div
              role="dialog"
              aria-modal="true"
              aria-label={`Page ${lightboxIdx + 1} zoom preview`}
              className="fixed inset-0 z-50 bg-black/85 backdrop-blur-sm flex items-center justify-center p-4"
              onClick={() => setLightboxIdx(null)}
            >
              <div
                className="relative max-w-4xl max-h-[90vh] overflow-auto rounded-xl"
                onClick={(e) => e.stopPropagation()}
              >
                <button
                  type="button"
                  onClick={() => setLightboxIdx(null)}
                  aria-label="Close lightbox"
                  className="fixed top-5 right-5 p-2 rounded-full bg-white/15 hover:bg-white/25 text-white"
                >
                  <X className="h-5 w-5" />
                </button>
                <img
                  src={
                    effectiveArabic && detail.images[lightboxIdx].translated_url
                      ? detail.images[lightboxIdx].translated_url
                      : detail.images[lightboxIdx].url
                  }
                  alt={`Zoomed page ${lightboxIdx + 1}`}
                  referrerPolicy="no-referrer"
                  className="max-h-[88vh] w-auto rounded-lg shadow-2xl"
                />
              </div>
            </div>
          )}
        </div>
      ) : (
        /* Mode 4: Single-Page Reader */
        <div className="space-y-4">
          <div className="flex flex-wrap items-center justify-between gap-3 px-4 py-2.5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] text-xs">
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={activePageIdx <= 0}
                onClick={() => setActivePageIdx((p) => Math.max(0, p - 1))}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
              >
                <ArrowLeft className="h-3.5 w-3.5" />
                <span>Prev</span>
              </button>
              <span className="font-mono-tabular font-semibold px-2 text-slate-900 dark:text-white">
                {activePageIdx + 1} / {detail.images.length}
              </span>
              <button
                type="button"
                disabled={activePageIdx >= detail.images.length - 1}
                onClick={() => setActivePageIdx((p) => Math.min(detail.images.length - 1, p + 1))}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
              >
                <span>Next</span>
                <ArrowRight className="h-3.5 w-3.5" />
              </button>
            </div>

            <div className="flex flex-wrap items-center gap-2">
              <button
                type="button"
                onClick={() => setSingleZoom((z) => Math.max(50, z - 15))}
                aria-label="Zoom out"
                className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
              >
                <ZoomOut className="h-3.5 w-3.5" />
              </button>
              <span className="font-mono-tabular w-10 text-center">{singleZoom}%</span>
              <button
                type="button"
                onClick={() => setSingleZoom((z) => Math.min(180, z + 15))}
                aria-label="Zoom in"
                className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030]"
              >
                <ZoomIn className="h-3.5 w-3.5" />
              </button>

              <button
                type="button"
                onClick={() => setSingleFit((f) => (f === 'width' ? 'height' : 'width'))}
                className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] font-medium hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
              >
                Fit: {singleFit === 'width' ? 'Width' : 'Height'}
              </button>

              {detail.images[activePageIdx]?.translated_url && (
                <button
                  type="button"
                  onClick={() => setSingleCurtain((c) => !c)}
                  className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border font-semibold whitespace-nowrap ${
                    singleCurtain
                      ? 'border-indigo-500 bg-indigo-500/15 text-indigo-600 dark:text-indigo-300'
                      : 'border-slate-200 dark:border-[#23293a] text-slate-700 dark:text-slate-200'
                  }`}
                >
                  <Columns2 className="h-3.5 w-3.5" />
                  <span>Split Curtain</span>
                </button>
              )}
            </div>
          </div>

          <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-slate-950/5 dark:bg-[#07090e] p-6 flex justify-center overflow-auto max-h-[calc(100vh-260px)]">
            {detail.images[activePageIdx] && (
              <div
                style={{
                  width: singleFit === 'width' ? `${Math.round(singleZoom * 0.72)}%` : 'auto',
                }}
              >
                {singleCurtain && detail.images[activePageIdx].translated_url ? (
                  <SplitCurtainViewer
                    originalUrl={detail.images[activePageIdx].url}
                    translatedUrl={detail.images[activePageIdx].translated_url!}
                    alt={`Page ${activePageIdx + 1}`}
                    className="rounded-lg shadow-2xl"
                  />
                ) : (
                  <img
                    src={
                      effectiveArabic && detail.images[activePageIdx].translated_url
                        ? detail.images[activePageIdx].translated_url
                        : detail.images[activePageIdx].url
                    }
                    alt={`Page ${activePageIdx + 1}`}
                    referrerPolicy="no-referrer"
                    style={singleFit === 'height' ? { maxHeight: `${Math.round(singleZoom * 0.72)}vh` } : undefined}
                    className="w-full h-auto block rounded-lg shadow-2xl"
                  />
                )}
              </div>
            )}
          </div>
        </div>
      )}

      {/* Compact Keyboard Shortcuts Modal (?) */}
      {shortcutsOpen && (
        <div
          role="dialog"
          aria-modal="true"
          aria-label="Keyboard shortcuts"
          onClick={() => setShortcutsOpen(false)}
          className="fixed inset-0 z-50 bg-black/60 backdrop-blur-xs flex items-center justify-center p-4"
        >
          <div
            onClick={(e) => e.stopPropagation()}
            className="w-full max-w-md rounded-2xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] shadow-2xl overflow-hidden"
          >
            <div className="px-4 py-3 border-b border-slate-200 dark:border-[#23293a] flex items-center justify-between">
              <h2 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
                <HelpCircle className="h-4 w-4 text-indigo-500" aria-hidden="true" />
                <span>Studio Keyboard Shortcuts</span>
              </h2>
              <button
                type="button"
                onClick={() => setShortcutsOpen(false)}
                aria-label="Close shortcuts modal"
                className="p-1 rounded-md text-slate-500 hover:bg-slate-100 dark:hover:bg-[#1a2030]"
              >
                <X className="h-4 w-4" />
              </button>
            </div>
            <div className="p-4 divide-y divide-slate-200/70 dark:divide-[#1f2536] text-xs">
              {[
                { keys: 'Space (hold)', desc: 'Peek original untranslated page' },
                { keys: 'J / ↓ / PgDn', desc: 'Scroll down (Webtoon / Lecture)' },
                { keys: 'K / ↑ / PgUp', desc: 'Scroll up (Webtoon / Lecture)' },
                { keys: 'A', desc: 'Toggle Arabic / Original' },
                { keys: 'S', desc: 'Toggle Auto-Scroll' },
                { keys: 'F', desc: 'Toggle Fullscreen' },
                { keys: 'N / P', desc: 'Next / Previous chapter' },
                { keys: '+ / -', desc: 'Increase / Decrease reading width' },
                { keys: '← / →', desc: 'Previous / Next page (Single Page)' },
                { keys: 'Esc', desc: 'Exit Lecture / Close modal or lightbox' },
                { keys: '?', desc: 'Show / Hide this shortcuts dialog' },
              ].map((s) => (
                <div key={s.keys} className="py-2 flex items-center justify-between gap-3">
                  <span className="text-slate-600 dark:text-slate-300">{s.desc}</span>
                  <kbd className="px-2 py-0.5 rounded bg-slate-100 dark:bg-[#0b0d14] border border-slate-200 dark:border-[#23293a] font-mono-tabular text-[11px] font-semibold text-slate-800 dark:text-slate-200 whitespace-nowrap">
                    {s.keys}
                  </kbd>
                </div>
              ))}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
