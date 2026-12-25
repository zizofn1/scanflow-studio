import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { ArrowLeft, HelpCircle, Layers, X } from 'lucide-react';
import type {
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  GlossaryMode,
  PendingGlossaryDraft,
  PipelineJobEvent,
  PipelineLang,
  ReadingProgressEntry,
  StudioViewMode,
} from '../../types/scanflow';
import { normalizePipelineLang } from '../../utils/lang';
import {
  cancelPipelineJob,
  fetchActiveJobs,
  fetchCaptureDetail,
  reTypesetSinglePage,
  resetCapturePipeline,
  saveBubbles,
  startPipelineJob,
  subscribeToPipelineJob,
} from '../../services/api';
import { withCacheBuster } from '../../utils/bubbleCanvas';
import {
  decideAutoAllAction,
  inspectChapterForAutoAll,
  type AutoAllPreflightInfo,
} from '../../utils/pipelinePreflight';
import { BubbleEditorView } from '../BubbleEditorView';
import { ConfirmDialog } from '../ConfirmDialog';
import { GridView } from './GridView';
import { LectureView } from './LectureView';
import { PipelineBar, type PipelineRunOptions } from './PipelineBar';
import { SingleView } from './SingleView';
import { WebtoonView } from './WebtoonView';

interface StudioSpaceProps {
  chapter: CaptureSummary | null;
  detail: CaptureDetail | null;
  loadingDetail: boolean;
  seriesChapters: CaptureSummary[];
  glossarySeriesList: string[];
  autoTriggerToken: number;
  initialViewMode?: StudioViewMode;
  initialFlaggedOnly?: boolean;
  initialPageIdx?: number;
  openToken?: number;
  readingProgress?: Record<string, ReadingProgressEntry>;
  onSaveReadingProgress?: (
    folder: string,
    payload: { pct: number; series?: string; title?: string; updated_at?: string }
  ) => void | Promise<void>;
  onMarkChapterRead?: () => void;
  onUnsavedChangesChange?: (dirty: boolean) => void;
  onOpenGlossaryDraft?: (draft: PendingGlossaryDraft) => void;
  onUpdateDetail: (updater: (prev: CaptureDetail | null) => CaptureDetail | null) => void;
  onRefreshCaptures: () => Promise<void>;
  onSelectChapter: (chapter: CaptureSummary) => void;
  onBackToLibrary: () => void;
  onBackToSeries?: (seriesName: string) => void;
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
  initialFlaggedOnly = false,
  initialPageIdx,
  openToken = 0,
  readingProgress,
  onSaveReadingProgress,
  onMarkChapterRead,
  onUnsavedChangesChange,
  onOpenGlossaryDraft,
  onUpdateDetail,
  onRefreshCaptures,
  onSelectChapter,
  onBackToLibrary,
  onBackToSeries,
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
  const [smartStitch, setSmartStitch] = useState<boolean>(savedPrefs.smartStitch !== undefined ? Boolean(savedPrefs.smartStitch) : true);
  const [glossaryMode, setGlossaryMode] = useState<GlossaryMode>(() => {
    if (savedPrefs.glossaryMode === 'off' || savedPrefs.glossaryMode === 'after' || savedPrefs.glossaryMode === 'before') {
      return savedPrefs.glossaryMode;
    }
    return savedPrefs.autoGlossary ? 'before' : 'off';
  });
  const [overwriteManualEdits, setOverwriteManualEdits] = useState<boolean>(false);
  const [editorFlaggedOnly, setEditorFlaggedOnly] = useState<boolean>(false);
  const [hasUnsavedEdits, setHasUnsavedEdits] = useState<boolean>(false);
  const [pendingDiscardAction, setPendingDiscardAction] = useState<{
    label: string;
    onConfirm: () => void;
  } | null>(null);
  const [autoAllPreflight, setAutoAllPreflight] = useState<AutoAllPreflightInfo | null>(null);
  const [autoAllResetBusy, setAutoAllResetBusy] = useState<boolean>(false);
  const [draftResetToken, setDraftResetToken] = useState<number>(0);
  const [shortcutsOpen, setShortcutsOpen] = useState<boolean>(false);
  const [showArabic, setShowArabic] = useState<boolean>(savedPrefs.showArabic !== undefined ? Boolean(savedPrefs.showArabic) : true);
  const [peekingOriginal, setPeekingOriginal] = useState(false);

  // SSE job state
  const [activeJob, setActiveJob] = useState<PipelineJobEvent | null>(null);
  const unsubscribeRef = useRef<(() => void) | null>(null);
  const lastAutoTokenRef = useRef(0);
  const activeFolderRef = useRef<string | null>(chapter?.folder ?? null);
  const detailFetchSeqRef = useRef(0);

  useEffect(() => {
    activeFolderRef.current = chapter?.folder ?? null;
  }, [chapter?.folder]);

  // Sync initialViewMode / initialFlaggedOnly / initialPageIdx when opening a chapter
  useEffect(() => {
    setViewMode(initialViewMode);
    setEditorFlaggedOnly(Boolean(initialFlaggedOnly));
    if (typeof initialPageIdx === 'number' && initialPageIdx >= 0) {
      setActivePageIdx(initialPageIdx);
    }
    setHasUnsavedEdits(false);
  }, [chapter?.folder, initialViewMode, initialFlaggedOnly, initialPageIdx, openToken]);

  useEffect(() => {
    onUnsavedChangesChange?.(hasUnsavedEdits);
  }, [hasUnsavedEdits, onUnsavedChangesChange]);

  const confirmDiscardIfDirty = useCallback(
    (actionLabel: string, onProceed: () => void) => {
      if (!hasUnsavedEdits) {
        onProceed();
        return;
      }
      setPendingDiscardAction({
        label: actionLabel,
        onConfirm: () => {
          setHasUnsavedEdits(false);
          setDraftResetToken((t) => t + 1);
          onProceed();
        },
      });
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

  useEffect(() => {
    try {
      localStorage.setItem(
        'scanflow_studio_prefs',
        JSON.stringify({
          pipelineLang,
          smartStitch,
          glossaryMode,
          autoGlossary: glossaryMode !== 'off',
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
  }, [pipelineLang, smartStitch, glossaryMode, showArabic, readingWidthPct, gapless, autoScrollSpeed, readerBg, readerBrightness]);

  // Single-page, editor page cursor, and lightbox cursor
  const [activePageIdx, setActivePageIdx] = useState(0);
  const [lightboxIdx, setLightboxIdx] = useState<number | null>(null);

  const scrollContainerRef = useRef<HTMLDivElement | null>(null);
  const nextChapterRef = useRef<CaptureSummary | null>(null);
  const prevChapterRef = useRef<CaptureSummary | null>(null);

  // Sync glossary selector when chapter changes (never fall back to glossarySeriesList[0])
  useEffect(() => {
    if (chapter?.series && glossarySeriesList.includes(chapter.series)) {
      setSelectedGlossary(chapter.series);
    } else {
      setSelectedGlossary('');
    }
    setActivePageIdx(0);
    setLightboxIdx(null);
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
          const target = nextChapterRef.current;
          confirmDiscardIfDirty('switch chapters', () => {
            if (chapter?.folder) {
              void onSaveReadingProgress?.(chapter.folder, {
                pct: 100,
                series: chapter.series || '',
                title: chapter.title || chapter.folder,
                updated_at: new Date().toISOString(),
              });
              onMarkChapterRead?.();
            }
            onSelectChapter(target);
          });
        } else if (k === 'p' && prevChapterRef.current) {
          const target = prevChapterRef.current;
          confirmDiscardIfDirty('switch chapters', () => {
            onSelectChapter(target);
          });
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

    const onWindowBlur = () => {
      setPeekingOriginal(false);
    };

    window.addEventListener('keydown', onKeyDown);
    window.addEventListener('keyup', onKeyUp);
    window.addEventListener('blur', onWindowBlur);
    return () => {
      window.removeEventListener('keydown', onKeyDown);
      window.removeEventListener('keyup', onKeyUp);
      window.removeEventListener('blur', onWindowBlur);
    };
  }, [detail, lightboxIdx, viewMode, shortcutsOpen, confirmDiscardIfDirty, initialViewMode, onBackToLibrary, onSelectChapter, chapter?.folder, chapter?.series, chapter?.title, onMarkChapterRead, onSaveReadingProgress]);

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

  const executePipeline = useCallback(
    async (opts: PipelineRunOptions) => {
      if (!chapter) return;
      const runFolder = chapter.folder;
      if (hasUnsavedEdits) {
        setHasUnsavedEdits(false);
        setDraftResetToken((t) => t + 1);
      }
      unsubscribeRef.current?.();

      const req = {
        folder: chapter.folder,
        lang: pipelineLang,
        series: selectedGlossary || chapter.series || null,
        auto_stitch: smartStitch,
        run_ocr: opts.run_ocr,
        run_translate: opts.run_translate,
        run_typeset: opts.run_typeset,
        stream_pages: opts.flagged_only ? false : true,
        resume: Boolean(opts.resume),
        ctx_window: 1,
        overwrite_manual_edits: overwriteManualEdits,
        flagged_only: Boolean(opts.flagged_only),
        bypass_tm_cache: Boolean(opts.bypass_tm_cache || opts.flagged_only),
        repair_from_prev: Boolean(opts.repair_from_prev),
        auto_glossary: glossaryMode !== 'off',
        glossary_mode: glossaryMode,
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

        const appliedPages = new Set<number>();
        unsubscribeRef.current = subscribeToPipelineJob(
          started.job_id,
          req,
          (event) => {
            setActiveJob(event);

            // Live page-by-page DOM swap only for newly completed pages
            if (event.completed_pages && event.completed_pages.length > 0) {
              const newPages = event.completed_pages.filter((cp) => !appliedPages.has(cp.page_idx));
              if (newPages.length > 0) {
                for (const cp of newPages) {
                  appliedPages.add(cp.page_idx);
                }
                onUpdateDetail((prev) => {
                  if (!prev || prev.folder !== event.folder) return prev;
                  const nextImages = [...(prev.images || [])];
                  const nextTranslated = [...(prev.translated_pages || [])];
                  for (const cp of newPages) {
                    if (nextImages[cp.page_idx]) {
                      nextImages[cp.page_idx] = {
                        ...nextImages[cp.page_idx],
                        translated_url: opts.run_typeset
                          ? cp.url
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
            }

            if (event.status === 'done') {
              unsubscribeRef.current = null;
              onLog('Pipeline', `${opts.label} terminé en ${event.elapsed_sec}s.`, 'success');
              if (event.repair_stats) {
                const rs = event.repair_stats;
                onNotify(
                  'Réparation terminée',
                  `Réparé : ${rs.reused_count} réutilisées, ${rs.newly_translated_needed} nouvelles traduites, ${rs.recovered_ocr_count} récupérées par OCR`,
                  'success'
                );
              } else {
                onNotify(`${opts.label} terminé`, event.message, 'success');
              }
              const touchedSet = new Set((event.completed_pages || []).map((cp) => cp.page_idx));
              const doneStamp = Date.now();
              const reqSeq = ++detailFetchSeqRef.current;
              void fetchCaptureDetail(runFolder)
                .then((fresh) => {
                  if (reqSeq !== detailFetchSeqRef.current || activeFolderRef.current !== runFolder) {
                    return;
                  }
                  onUpdateDetail((prev) => {
                    if (prev && prev.folder !== fresh.folder) return prev;
                    const prevImages = prev?.folder === fresh.folder ? prev.images || [] : [];
                    const mergedImages = (fresh.images || []).map((img, idx) => {
                      const prevUrl = prevImages[idx]?.translated_url;
                      if (opts.flagged_only && !touchedSet.has(idx)) {
                        return { ...img, translated_url: prevUrl || img.translated_url };
                      }
                      if (img.translated_url) {
                        return { ...img, translated_url: withCacheBuster(img.translated_url, doneStamp) };
                      }
                      return img;
                    });
                    return { ...fresh, images: mergedImages };
                  });
                })
                .catch(() => {
                  // Leave current detail intact if refresh fails transiently
                });
              onRefreshCaptures();
            } else if (event.status === 'cancelled') {
              unsubscribeRef.current = null;
              onLog('Pipeline', `${opts.label} annulé.`, 'warn');
              onNotify('Pipeline annulé', 'Le traitement en cours a été arrêté.', 'warning');
            } else if (event.status === 'error') {
              unsubscribeRef.current = null;
              onLog('Pipeline', `Erreur: ${event.error || event.message}`, 'error');
              onNotify('Pipeline error', event.error || event.message, 'error');
            }
          },
          (errMsg) => {
            unsubscribeRef.current = null;
            onNotify('Stream error', errMsg, 'error');
            setActiveJob((prev) => (prev ? { ...prev, status: 'error', message: errMsg } : null));
          }
        );
      } catch (err) {
        onNotify('Failed to start pipeline', err instanceof Error ? err.message : 'Unknown error', 'error');
      }
    },
    [chapter, detail?.images.length, hasUnsavedEdits, onLog, onNotify, onRefreshCaptures, onUpdateDetail, overwriteManualEdits, pipelineLang, selectedGlossary, smartStitch, glossaryMode]
  );

  const runPipeline = useCallback(
    (opts: PipelineRunOptions) => {
      if (!opts.skipDirtyConfirm && hasUnsavedEdits) {
        confirmDiscardIfDirty(`run ${opts.label}`, () => {
          void executePipeline({ ...opts, skipDirtyConfirm: true });
        });
        return;
      }
      void executePipeline(opts);
    },
    [confirmDiscardIfDirty, executePipeline, hasUnsavedEdits]
  );

  const handleRequestAutoAll = useCallback(() => {
    if (!chapter) return;
    const info = inspectChapterForAutoAll(chapter, detail);
    if (decideAutoAllAction(info) === 'run_immediately') {
      runPipeline({ run_ocr: true, run_translate: true, run_typeset: true, label: 'Auto All' });
      return;
    }
    setAutoAllPreflight(info);
  }, [chapter, detail, runPipeline]);

  const handleAutoAllRestart = useCallback(async () => {
    if (!chapter) return;
    const doResetAndStart = async () => {
      setAutoAllResetBusy(true);
      try {
        await resetCapturePipeline(chapter.folder);
        onUpdateDetail((prev) => {
          if (!prev || prev.folder !== chapter.folder) return prev;
          return {
            ...prev,
            has_ocr: false,
            has_translation: false,
            has_typeset: false,
            has_translated_vault: false,
            has_prev_translations: false,
            ocr_bubble_count: 0,
            translated_bubble_count: 0,
            translated_pages_count: 0,
            pipeline_state: 'clean',
            ocr_pages: [],
            translated_pages: [],
            images: (prev.images || []).map((img) => ({
              ...img,
              translated_url: undefined,
              debug_url: undefined,
            })),
          };
        });
        await onRefreshCaptures();
        setAutoAllPreflight(null);
        await executePipeline({
          run_ocr: true,
          run_translate: true,
          run_typeset: true,
          resume: false,
          skipDirtyConfirm: true,
          label: 'Auto All',
        });
      } catch (err) {
        onNotify(
          'Impossible de réinitialiser',
          err instanceof Error ? err.message : 'Erreur lors de la réinitialisation du chapitre.',
          'error'
        );
      } finally {
        setAutoAllResetBusy(false);
      }
    };

    if (hasUnsavedEdits) {
      setAutoAllPreflight(null);
      confirmDiscardIfDirty('réinitialiser et relancer Auto All', () => {
        void doResetAndStart();
      });
      return;
    }
    await doResetAndStart();
  }, [chapter, confirmDiscardIfDirty, executePipeline, hasUnsavedEdits, onNotify, onRefreshCaptures, onUpdateDetail]);

  // Handle "Auto All" one-click trigger coming from Library or Command Palette
  useEffect(() => {
    if (autoTriggerToken > 0 && autoTriggerToken !== lastAutoTokenRef.current && chapter && detail) {
      lastAutoTokenRef.current = autoTriggerToken;
      handleRequestAutoAll();
    }
  }, [autoTriggerToken, chapter, detail, handleRequestAutoAll]);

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
      const appliedPages = new Set<number>();
      unsubscribeRef.current = subscribeToPipelineJob(
        running.job_id,
        dummyReq,
        (event) => {
          setActiveJob(event);
          if (event.completed_pages && event.completed_pages.length > 0) {
            const newPages = event.completed_pages.filter((cp) => !appliedPages.has(cp.page_idx));
            if (newPages.length > 0) {
              for (const cp of newPages) {
                appliedPages.add(cp.page_idx);
              }
              onUpdateDetail((prev) => {
                if (!prev || prev.folder !== event.folder) return prev;
                const nextImages = [...(prev.images || [])];
                for (const cp of newPages) {
                  if (nextImages[cp.page_idx]) {
                    nextImages[cp.page_idx] = {
                      ...nextImages[cp.page_idx],
                      translated_url: cp.url,
                    };
                  }
                }
                return { ...prev, images: nextImages };
              });
              setShowArabic(true);
            }
          }
          if (event.status === 'done') {
            unsubscribeRef.current = null;
            onNotify('Auto All terminé', event.message, 'success');
            onRefreshCaptures();
          } else if (event.status === 'cancelled' || event.status === 'error') {
            unsubscribeRef.current = null;
          }
        },
        () => {
          unsubscribeRef.current = null;
        }
      );
    });
    return () => {
      cancelled = true;
      unsubscribeRef.current?.();
      unsubscribeRef.current = null;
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
      <PipelineBar
        chapter={chapter}
        detail={detail}
        viewMode={viewMode}
        onSelectViewMode={(mode) => {
          if (viewMode === 'editor' && mode !== 'editor') {
            confirmDiscardIfDirty('switch view modes', () => setViewMode(mode));
            return;
          }
          setViewMode(mode);
        }}
        onBackToLibrary={onBackToLibrary}
        pipelineLang={pipelineLang}
        onChangePipelineLang={setPipelineLang}
        selectedGlossary={selectedGlossary}
        onChangeSelectedGlossary={setSelectedGlossary}
        glossarySeriesList={glossarySeriesList}
        smartStitch={smartStitch}
        onChangeSmartStitch={setSmartStitch}
        glossaryMode={glossaryMode}
        onChangeGlossaryMode={setGlossaryMode}
        overwriteManualEdits={overwriteManualEdits}
        onChangeOverwriteManualEdits={setOverwriteManualEdits}
        totalManualEdits={totalManualEdits}
        totalNeedsReview={totalNeedsReview}
        onOpenFlaggedEditor={() => {
          if (firstFlaggedPageIdx >= 0) {
            setActivePageIdx(firstFlaggedPageIdx);
            setEditorFlaggedOnly(true);
          }
          setViewMode('editor');
        }}
        hasUnsavedEdits={hasUnsavedEdits}
        onOpenShortcuts={() => setShortcutsOpen(true)}
        activeJob={activeJob}
        onRunPipeline={runPipeline}
        onRequestAutoAll={handleRequestAutoAll}
        onCancelJob={handleCancelJob}
        onDismissJob={() => setActiveJob(null)}
        effectiveArabic={effectiveArabic}
        onSetShowArabic={setShowArabic}
        peekingOriginal={peekingOriginal}
        onSetPeekingOriginal={setPeekingOriginal}
        onOpenGlossaryDraft={onOpenGlossaryDraft}
        onRefreshCaptures={onRefreshCaptures}
        onNotify={onNotify}
        onLog={onLog}
      />

      {/* Main Content Area by View Mode */}
      {loadingDetail || !detail ? (
        <div className="rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] p-16 text-center text-xs text-slate-500 dark:text-slate-400">
          Loading chapter pages & OCR bubbles...
        </div>
      ) : viewMode === 'lecture' ? (
        <LectureView
          chapter={chapter}
          detail={detail}
          scrollContainerRef={scrollContainerRef}
          readingWidthPct={readingWidthPct}
          onChangeReadingWidthPct={setReadingWidthPct}
          readerBrightness={readerBrightness}
          onChangeReaderBrightness={setReaderBrightness}
          readerBg={readerBg}
          onChangeReaderBg={setReaderBg}
          autoScroll={autoScroll}
          onToggleAutoScroll={() => setAutoScroll((v) => !v)}
          autoScrollSpeed={autoScrollSpeed}
          onChangeAutoScrollSpeed={setAutoScrollSpeed}
          showArabic={showArabic}
          effectiveArabic={effectiveArabic}
          onToggleArabic={() => setShowArabic((v) => !v)}
          activeJob={activeJob}
          onRunPipeline={runPipeline}
          prevChapter={prevChapter}
          nextChapter={nextChapter}
          onSelectChapter={onSelectChapter}
          onExitLecture={() => {
            setAutoScroll(false);
            if (initialViewMode === 'lecture') {
              onBackToLibrary();
            } else {
              setViewMode('webtoon');
            }
          }}
          savedPct={readingProgress?.[chapter.folder]?.pct}
          onSaveReadingProgress={onSaveReadingProgress}
          onMarkChapterRead={onMarkChapterRead}
          onBackToSeries={onBackToSeries}
        />
      ) : viewMode === 'webtoon' ? (
        <WebtoonView
          chapter={chapter}
          detail={detail}
          scrollContainerRef={scrollContainerRef}
          readingWidthPct={readingWidthPct}
          onChangeReadingWidthPct={setReadingWidthPct}
          gapless={gapless}
          onToggleGapless={() => setGapless((g) => !g)}
          autoScroll={autoScroll}
          onToggleAutoScroll={() => setAutoScroll((a) => !a)}
          autoScrollSpeed={autoScrollSpeed}
          onChangeAutoScrollSpeed={setAutoScrollSpeed}
          effectiveArabic={effectiveArabic}
          prevChapter={prevChapter}
          nextChapter={nextChapter}
          onSelectChapter={onSelectChapter}
          onEditPage={(pageIdx) => {
            setActivePageIdx(pageIdx);
            setViewMode('editor');
          }}
          savedPct={readingProgress?.[chapter.folder]?.pct}
          onSaveReadingProgress={onSaveReadingProgress}
          onMarkChapterRead={onMarkChapterRead}
          onBackToSeries={onBackToSeries}
        />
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
          draftResetToken={draftResetToken}
          retranslatingFlagged={activeJob?.status === 'running'}
          onRetranslateFlagged={() =>
            void runPipeline({
              run_ocr: false,
              run_translate: true,
              run_typeset: true,
              flagged_only: true,
              bypass_tm_cache: true,
              skipDirtyConfirm: true,
              label: 'Retraduire signalés',
            })
          }
          onSaveAndReTypeset={handleSaveAndReTypesetPage}
        />
      ) : viewMode === 'grid' ? (
        <GridView
          detail={detail}
          effectiveArabic={effectiveArabic}
          lightboxIdx={lightboxIdx}
          onChangeLightboxIdx={setLightboxIdx}
          onEditPage={(pageIdx) => {
            setActivePageIdx(pageIdx);
            setViewMode('editor');
          }}
        />
      ) : (
        <SingleView
          chapter={chapter}
          detail={detail}
          activePageIdx={activePageIdx}
          onChangePageIdx={setActivePageIdx}
          effectiveArabic={effectiveArabic}
          prevChapter={prevChapter}
          nextChapter={nextChapter}
          onSelectChapter={onSelectChapter}
          onBackToSeries={onBackToSeries}
          onSaveReadingProgress={onSaveReadingProgress}
          onMarkChapterRead={onMarkChapterRead}
        />
      )}

      <ConfirmDialog
        open={autoAllPreflight !== null}
        title={
          autoAllPreflight?.state === 'completed'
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
          setAutoAllPreflight(null);
          runPipeline({
            run_ocr: true,
            run_translate: true,
            run_typeset: true,
            resume: true,
            label: 'Auto All (Continuer)',
          });
        }}
        onSecondary={() => {
          void handleAutoAllRestart();
        }}
        onCancel={() => setAutoAllPreflight(null)}
      >
        {autoAllPreflight && (
          <div className="mt-2 space-y-1.5 text-[11px]">
            <div className="flex flex-wrap items-center gap-2">
              <span
                className={`px-2 py-0.5 rounded-full font-bold ${
                  autoAllPreflight.state === 'completed'
                    ? 'bg-emerald-500/15 text-emerald-700 dark:text-emerald-300'
                    : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                }`}
              >
                {autoAllPreflight.state === 'completed' ? 'Terminé' : 'En cours / Partiel'}
              </span>
              <span className="text-slate-600 dark:text-slate-300">
                {autoAllPreflight.summaryText}
              </span>
            </div>
            {autoAllPreflight.manualEditCount > 0 && (
              <p className="text-amber-700 dark:text-amber-300 font-medium">
                {autoAllPreflight.manualEditCount} édition(s) manuelle(s) seront préservées avec « Continuer », mais supprimées avec « Recommencer depuis le début ».
              </p>
            )}
          </div>
        )}
      </ConfirmDialog>

      <ConfirmDialog
        open={pendingDiscardAction !== null}
        title="Modifications non enregistrées"
        description={`Vous avez des modifications de bulles non enregistrées. Les ignorer et ${pendingDiscardAction?.label || 'quitter cette vue'} ?`}
        confirmLabel="Ignorer et continuer"
        cancelLabel="Annuler"
        variant="warning"
        onConfirm={() => {
          const action = pendingDiscardAction;
          setPendingDiscardAction(null);
          action?.onConfirm();
        }}
        onCancel={() => setPendingDiscardAction(null)}
      />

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
