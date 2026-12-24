import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import {
  AlertTriangle,
  Check,
  ChevronLeft,
  ChevronRight,
  Eye,
  EyeOff,
  Filter,
  Loader2,
  RefreshCw,
  Trash2,
  VolumeX,
} from 'lucide-react';
import type { CaptureDetail, CaptureImageItem, CapturePageData, OcrBubble } from '../types/scanflow';
import { hitTestBubble, scaleBubbleBox } from '../utils/bubbleCanvas';

export function resolveDraftSync(params: {
  currentFolder: string;
  nextFolder: string;
  isDirty: boolean;
  currentDraft: CapturePageData[];
  nextSourcePages: CapturePageData[];
}): { pagesDraft: CapturePageData[]; dirty: boolean; didReset: boolean } {
  const { currentFolder, nextFolder, isDirty, currentDraft, nextSourcePages } = params;
  if (currentFolder === nextFolder && isDirty) {
    return { pagesDraft: currentDraft, dirty: true, didReset: false };
  }
  return {
    pagesDraft: structuredClone(nextSourcePages),
    dirty: false,
    didReset: true,
  };
}

export function patchBubbleInDraft(
  pages: CapturePageData[],
  activePageIdx: number,
  bubbleIdx: number,
  patch: Partial<OcrBubble>,
  images?: CaptureImageItem[]
): CapturePageData[] {
  const nextPages = pages.map((p) => p);
  while (nextPages.length <= activePageIdx) {
    const idx = nextPages.length;
    nextPages.push({
      page_idx: idx,
      filename: images?.[idx]?.filename || `page_${idx + 1}.jpg`,
      bubbles: [],
    });
  }
  const targetPage = nextPages[activePageIdx];
  const stampsUserEdit =
    'text' in patch || 'translation' in patch || 'skip' in patch || 'is_sfx' in patch;
  const nextBubbles = targetPage.bubbles.map((b, bIdx) => {
    if (bIdx !== bubbleIdx) return b;
    return stampsUserEdit
      ? { ...b, ...patch, edited_by: 'user' as const }
      : { ...b, ...patch };
  });
  nextPages[activePageIdx] = { ...targetPage, bubbles: nextBubbles };
  return nextPages;
}

interface BubbleEditorViewProps {
  detail: CaptureDetail;
  activePageIdx: number;
  onChangePageIdx: (idx: number) => void;
  showArabic: boolean;
  flaggedOnly?: boolean;
  onFlaggedOnlyChange?: (val: boolean) => void;
  onDirtyChange?: (dirty: boolean) => void;
  draftResetToken?: number;
  onRetranslateFlagged?: () => void;
  retranslatingFlagged?: boolean;
  onSaveAndReTypeset: (pages: CapturePageData[], pageIdx: number) => Promise<void>;
}

export function BubbleEditorView({
  detail,
  activePageIdx,
  onChangePageIdx,
  showArabic,
  flaggedOnly: flaggedOnlyProp,
  onFlaggedOnlyChange,
  onDirtyChange,
  draftResetToken,
  onRetranslateFlagged,
  retranslatingFlagged = false,
  onSaveAndReTypeset,
}: BubbleEditorViewProps) {
  const [pagesDraft, setPagesDraft] = useState<CapturePageData[]>(() =>
    structuredClone(detail.translated_pages.length > 0 ? detail.translated_pages : detail.ocr_pages)
  );
  const [selectedBubbleIdx, setSelectedBubbleIdx] = useState<number>(0);
  const [showOverlay, setShowOverlay] = useState(true);
  const [internalFlaggedOnly, setInternalFlaggedOnly] = useState(false);
  const flaggedOnly = flaggedOnlyProp !== undefined ? flaggedOnlyProp : internalFlaggedOnly;
  const setFlaggedOnly = useCallback(
    (next: boolean | ((prev: boolean) => boolean)) => {
      const value = typeof next === 'function' ? next(flaggedOnly) : next;
      if (onFlaggedOnlyChange) {
        onFlaggedOnlyChange(value);
      } else {
        setInternalFlaggedOnly(value);
      }
    },
    [flaggedOnly, onFlaggedOnlyChange]
  );
  const [savingPage, setSavingPage] = useState(false);
  const [confirmRetranslateDirty, setConfirmRetranslateDirty] = useState(false);
  const [saveError, setSaveError] = useState<string | null>(null);
  const [dirty, setDirty] = useState(false);
  const [naturalSize, setNaturalSize] = useState<{ w: number; h: number }>({ w: 896, h: 1152 });

  const imgRef = useRef<HTMLImageElement | null>(null);
  const canvasRef = useRef<HTMLCanvasElement | null>(null);
  const textareaRefs = useRef<Record<number, HTMLTextAreaElement | null>>({});
  const cardRefs = useRef<Record<number, HTMLDivElement | null>>({});
  const focusTimerRef = useRef<ReturnType<typeof setTimeout> | null>(null);
  const lastFolderRef = useRef<string>(detail.folder);
  const lastResetTokenRef = useRef<number | undefined>(draftResetToken);
  const dirtyRef = useRef<boolean>(false);

  useEffect(() => {
    return () => {
      if (focusTimerRef.current !== null) {
        clearTimeout(focusTimerRef.current);
        focusTimerRef.current = null;
      }
    };
  }, []);

  useEffect(() => {
    dirtyRef.current = dirty;
  }, [dirty]);

  // Sync when chapter changes, reset token increments, or clean; never overwrite unsaved edits on background SSE ticks
  useEffect(() => {
    const nextSourcePages =
      detail.translated_pages.length > 0 ? detail.translated_pages : detail.ocr_pages;
    const prevFolder = lastFolderRef.current;
    const resetTriggered =
      draftResetToken !== undefined && draftResetToken !== lastResetTokenRef.current;
    lastResetTokenRef.current = draftResetToken;
    if (!resetTriggered && prevFolder === detail.folder && dirtyRef.current) {
      return;
    }
    lastFolderRef.current = detail.folder;
    dirtyRef.current = false;
    setPagesDraft((currentDraft) =>
      resolveDraftSync({
        currentFolder: prevFolder,
        nextFolder: detail.folder,
        isDirty: false,
        currentDraft,
        nextSourcePages,
      }).pagesDraft
    );
    setDirty(false);
  }, [detail.folder, detail.translated_pages, detail.ocr_pages, draftResetToken]);

  useEffect(() => {
    onDirtyChange?.(dirty);
  }, [dirty, onDirtyChange]);

  useEffect(() => {
    return () => {
      onDirtyChange?.(false);
    };
  }, [onDirtyChange]);

  const currentPage = pagesDraft[activePageIdx] || {
    page_idx: activePageIdx,
    filename: detail.images[activePageIdx]?.filename || `page_${activePageIdx + 1}.jpg`,
    bubbles: [],
  };

  const currentImage = detail.images[activePageIdx];
  const displaySrc =
    showArabic && currentImage?.translated_url ? currentImage.translated_url : currentImage?.url || '';

  const visibleBubbles = useMemo(() => {
    return currentPage.bubbles
      .map((bubble, idx) => ({ bubble, idx }))
      .filter(({ bubble }) => (!flaggedOnly ? true : Boolean(bubble.needs_review)));
  }, [currentPage.bubbles, flaggedOnly]);

  const flaggedCount = useMemo(
    () => currentPage.bubbles.filter((b) => b.needs_review).length,
    [currentPage.bubbles]
  );

  const totalFlaggedCount = useMemo(
    () =>
      pagesDraft.reduce(
        (sum, page) => sum + (page.bubbles || []).filter((b) => b.needs_review).length,
        0
      ),
    [pagesDraft]
  );

  const jumpToNextFlagged = () => {
    const flaggedLocations: Array<{ pageIdx: number; bubbleIdx: number }> = [];
    pagesDraft.forEach((page, pIdx) => {
      (page.bubbles || []).forEach((b, bIdx) => {
        if (b.needs_review) flaggedLocations.push({ pageIdx: pIdx, bubbleIdx: bIdx });
      });
    });
    if (flaggedLocations.length === 0) return;
    const next =
      flaggedLocations.find(
        (loc) =>
          loc.pageIdx > activePageIdx ||
          (loc.pageIdx === activePageIdx && loc.bubbleIdx > selectedBubbleIdx)
      ) || flaggedLocations[0];
    onChangePageIdx(next.pageIdx);
    setSelectedBubbleIdx(next.bubbleIdx);
    if (focusTimerRef.current !== null) {
      clearTimeout(focusTimerRef.current);
    }
    focusTimerRef.current = setTimeout(() => {
      focusTimerRef.current = null;
      cardRefs.current[next.bubbleIdx]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
      textareaRefs.current[next.bubbleIdx]?.focus();
    }, 60);
  };

  // Draw crisp OCR bounding boxes directly onto overlay canvas
  const drawOverlay = useCallback(() => {
    const canvas = canvasRef.current;
    const img = imgRef.current;
    if (!canvas || !img) return;

    const dispW = img.clientWidth;
    const dispH = img.clientHeight;
    if (dispW <= 0 || dispH <= 0) return;

    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(dispW * dpr);
    canvas.height = Math.round(dispH * dpr);
    canvas.style.width = `${dispW}px`;
    canvas.style.height = `${dispH}px`;

    const ctx = canvas.getContext('2d');
    if (!ctx) return;
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, dispW, dispH);

    if (!showOverlay) return;

    const natW = img.naturalWidth || naturalSize.w;
    const natH = img.naturalHeight || naturalSize.h;

    currentPage.bubbles.forEach((bubble, idx) => {
      if (!bubble.bubble_box) return;
      const rect = scaleBubbleBox(bubble.bubble_box, natW, natH, dispW, dispH);
      const isSelected = idx === selectedBubbleIdx;
      const isSkipped = Boolean(bubble.skip || bubble.is_sfx);
      const isFlagged = Boolean(bubble.needs_review);

      let stroke = '#10b981'; // Emerald = OK
      let fill = 'rgba(16, 185, 129, 0.12)';
      if (isSkipped) {
        stroke = '#94a3b8';
        fill = 'rgba(148, 163, 184, 0.12)';
      } else if (isFlagged) {
        stroke = '#f59e0b'; // Amber = needs_review
        fill = 'rgba(245, 158, 11, 0.16)';
      }
      if (isSelected) {
        stroke = '#8b5cf6'; // Violet = active selected
        fill = 'rgba(139, 92, 246, 0.22)';
      }

      ctx.save();
      ctx.fillStyle = fill;
      ctx.strokeStyle = stroke;
      ctx.lineWidth = isSelected ? 2.5 : 1.75;
      if (isSkipped) ctx.setLineDash([5, 4]);
      ctx.beginPath();
      ctx.roundRect(rect.x, rect.y, rect.w, rect.h, 6);
      ctx.fill();
      ctx.stroke();
      ctx.setLineDash([]);

      // Small corner index badge
      const badgeW = 22;
      const badgeH = 18;
      ctx.fillStyle = stroke;
      ctx.beginPath();
      ctx.roundRect(rect.x, Math.max(0, rect.y - badgeH - 2), badgeW, badgeH, 4);
      ctx.fill();

      ctx.fillStyle = '#ffffff';
      ctx.font = '700 10px "JetBrains Mono", monospace';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(String(idx + 1), rect.x + badgeW / 2, Math.max(0, rect.y - badgeH - 2) + badgeH / 2);
      ctx.restore();
    });
  }, [currentPage.bubbles, naturalSize.h, naturalSize.w, selectedBubbleIdx, showOverlay]);

  useEffect(() => {
    drawOverlay();
    const img = imgRef.current;
    if (!img || typeof ResizeObserver === 'undefined') return;
    const ro = new ResizeObserver(() => drawOverlay());
    ro.observe(img);
    return () => ro.disconnect();
  }, [drawOverlay, displaySrc]);

  const handleCanvasClick = (e: React.MouseEvent<HTMLCanvasElement>) => {
    const canvas = canvasRef.current;
    const img = imgRef.current;
    if (!canvas || !img) return;
    const rect = canvas.getBoundingClientRect();
    const px = e.clientX - rect.left;
    const py = e.clientY - rect.top;

    const hitIdx = hitTestBubble(
      currentPage.bubbles,
      px,
      py,
      img.naturalWidth || naturalSize.w,
      img.naturalHeight || naturalSize.h,
      img.clientWidth,
      img.clientHeight
    );

    if (hitIdx !== -1) {
      setSelectedBubbleIdx(hitIdx);
      if (flaggedOnly && !currentPage.bubbles[hitIdx]?.needs_review) {
        setFlaggedOnly(false);
      }
      if (focusTimerRef.current !== null) {
        clearTimeout(focusTimerRef.current);
      }
      focusTimerRef.current = setTimeout(() => {
        focusTimerRef.current = null;
        cardRefs.current[hitIdx]?.scrollIntoView({ behavior: 'smooth', block: 'center' });
        textareaRefs.current[hitIdx]?.focus();
      }, 30);
    }
  };

  const updateBubble = (bubbleIdx: number, patch: Partial<OcrBubble>) => {
    setPagesDraft((prev) =>
      patchBubbleInDraft(prev, activePageIdx, bubbleIdx, patch, detail.images)
    );
    dirtyRef.current = true;
    setDirty(true);
  };

  const deleteBubble = (bubbleIdx: number) => {
    setPagesDraft((prev) =>
      prev.map((page, pIdx) => {
        if (pIdx !== activePageIdx) return page;
        return { ...page, bubbles: page.bubbles.filter((_, i) => i !== bubbleIdx) };
      })
    );
    setSelectedBubbleIdx((prev) => Math.max(0, prev - 1));
    setDirty(true);
  };

  const handleSaveReTypeset = async () => {
    setSavingPage(true);
    setSaveError(null);
    try {
      await onSaveAndReTypeset(pagesDraft, activePageIdx);
      dirtyRef.current = false;
      setDirty(false);
    } catch (err) {
      setSaveError(err instanceof Error ? err.message : 'Échec de la sauvegarde / re-typeset.');
    } finally {
      setSavingPage(false);
    }
  };

  return (
    <div className="grid grid-cols-1 lg:grid-cols-12 gap-5 items-start">
      {/* Left Pane: Interactive Page + OCR Canvas Overlay */}
      <div className="lg:col-span-6 xl:col-span-7 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] overflow-hidden">
        <div className="px-4 py-2.5 border-b border-slate-200 dark:border-[#23293a] flex flex-wrap items-center justify-between gap-2">
          <div className="flex items-center gap-2">
            <button
              type="button"
              disabled={activePageIdx <= 0}
              onClick={() => {
                onChangePageIdx(activePageIdx - 1);
                setSelectedBubbleIdx(0);
              }}
              aria-label="Previous page"
              className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
            >
              <ChevronLeft className="h-4 w-4" />
            </button>
            <span className="text-xs font-mono-tabular font-semibold text-slate-800 dark:text-slate-100">
              Page {activePageIdx + 1} / {detail.images.length}
            </span>
            <button
              type="button"
              disabled={activePageIdx >= detail.images.length - 1}
              onClick={() => {
                onChangePageIdx(activePageIdx + 1);
                setSelectedBubbleIdx(0);
              }}
              aria-label="Next page"
              className="p-1.5 rounded-lg border border-slate-200 dark:border-[#23293a] hover:bg-slate-100 dark:hover:bg-[#1a2030] disabled:opacity-40"
            >
              <ChevronRight className="h-4 w-4" />
            </button>
          </div>

          <div className="flex items-center gap-3">
            <div className="hidden sm:flex items-center gap-2.5 text-[11px] text-slate-500 dark:text-slate-400">
              <span className="text-emerald-600 dark:text-emerald-400 font-medium">Green: OK</span>
              <span aria-hidden="true">·</span>
              <span className="text-amber-600 dark:text-amber-400 font-medium">Amber: Review</span>
              <span aria-hidden="true">·</span>
              <span className="text-violet-600 dark:text-violet-400 font-medium">Violet: Active</span>
            </div>
            <button
              type="button"
              onClick={() => setShowOverlay((v) => !v)}
              className="inline-flex items-center gap-1.5 px-2.5 py-1 rounded-lg border border-slate-200 dark:border-[#23293a] text-xs font-medium text-slate-700 dark:text-slate-200 hover:bg-slate-100 dark:hover:bg-[#1a2030] whitespace-nowrap"
            >
              {showOverlay ? <Eye className="h-3.5 w-3.5" /> : <EyeOff className="h-3.5 w-3.5" />}
              <span>{showOverlay ? 'Boxes On' : 'Boxes Off'}</span>
            </button>
          </div>
        </div>

        <div className="p-4 bg-slate-100/70 dark:bg-[#0b0d14] flex justify-center overflow-auto lg:max-h-[calc(100vh-230px)]">
          <div className="relative inline-block max-w-full">
            <img
              ref={imgRef}
              src={displaySrc}
              alt={`Page ${activePageIdx + 1}`}
              referrerPolicy="no-referrer"
              onLoad={(e) => {
                const target = e.currentTarget;
                setNaturalSize({ w: target.naturalWidth || 896, h: target.naturalHeight || 1152 });
                drawOverlay();
              }}
              className="max-w-full h-auto block rounded-lg shadow-lg"
            />
            <canvas
              ref={canvasRef}
              data-testid="bubble-overlay-canvas"
              onClick={handleCanvasClick}
              className="absolute inset-0 cursor-pointer"
            />
          </div>
        </div>
      </div>

      {/* Right Pane: Bubble List & RTL Arabic Editor */}
      <div className="lg:col-span-6 xl:col-span-5 rounded-xl border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#131722] flex flex-col lg:max-h-[calc(100vh-230px)]">
        <div className="px-4 py-3 border-b border-slate-200 dark:border-[#23293a] flex flex-wrap items-center justify-between gap-2 shrink-0">
          <div>
            <h2 className="text-sm font-bold text-slate-900 dark:text-white">
              OCR & Arabic Bubbles ({currentPage.bubbles.length})
            </h2>
            <p className="text-[11px] text-slate-500 dark:text-slate-400">
              Click any box on the page to jump to its Arabic editor
            </p>
          </div>

          <div className="flex flex-wrap items-center gap-2">
            {dirty && (
              <span className="inline-flex items-center gap-1.5 px-2 py-1 rounded-md border border-amber-500/40 bg-amber-500/15 text-amber-700 dark:text-amber-300 text-[11px] font-semibold animate-pulse whitespace-nowrap">
                Unsaved changes
              </span>
            )}
            {onRetranslateFlagged && totalFlaggedCount > 0 && (
              confirmRetranslateDirty ? (
                <div className="inline-flex items-center gap-1.5 px-2 py-1 rounded-lg border border-amber-500/50 bg-amber-500/15">
                  <span className="text-[11px] font-semibold text-amber-800 dark:text-amber-200">
                    Ignorer les modifs ?
                  </span>
                  <button
                    type="button"
                    onClick={() => {
                      setConfirmRetranslateDirty(false);
                      dirtyRef.current = false;
                      setDirty(false);
                      onRetranslateFlagged();
                    }}
                    className="px-2 py-0.5 rounded bg-amber-600 hover:bg-amber-500 text-white text-[10px] font-bold"
                  >
                    Oui
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirmRetranslateDirty(false)}
                    className="px-2 py-0.5 rounded bg-slate-200 dark:bg-[#23293a] text-slate-700 dark:text-slate-200 text-[10px] font-semibold"
                  >
                    Annuler
                  </button>
                </div>
              ) : (
                <button
                  type="button"
                  disabled={retranslatingFlagged || savingPage}
                  onClick={() => {
                    if (dirty) {
                      setConfirmRetranslateDirty(true);
                      return;
                    }
                    onRetranslateFlagged();
                  }}
                  title="Retraduire uniquement les bulles signalées (needs_review) en ignorant le cache TM"
                  className="inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg border border-amber-500/50 bg-amber-500/20 hover:bg-amber-500/30 text-amber-800 dark:text-amber-200 text-xs font-bold disabled:opacity-50 transition-colors whitespace-nowrap"
                >
                  {retranslatingFlagged ? (
                    <Loader2 className="h-3.5 w-3.5 animate-spin" aria-hidden="true" />
                  ) : (
                    <RefreshCw className="h-3.5 w-3.5" aria-hidden="true" />
                  )}
                  <span>Retraduire signalés ({totalFlaggedCount})</span>
                </button>
              )
            )}
            {totalFlaggedCount > 0 && (
              <button
                type="button"
                onClick={jumpToNextFlagged}
                className="inline-flex items-center gap-1 px-2.5 py-1.5 rounded-lg border border-amber-500/40 bg-amber-500/10 text-amber-700 dark:text-amber-300 text-xs font-semibold hover:bg-amber-500/20 whitespace-nowrap"
              >
                <AlertTriangle className="h-3.5 w-3.5" aria-hidden="true" />
                <span>Next Flagged ({totalFlaggedCount})</span>
              </button>
            )}
            <button
              type="button"
              onClick={() => setFlaggedOnly((f) => !f)}
              className={`inline-flex items-center gap-1.5 px-2.5 py-1.5 rounded-lg text-xs font-semibold border transition-colors whitespace-nowrap ${
                flaggedOnly
                  ? 'border-amber-500/50 bg-amber-500/15 text-amber-700 dark:text-amber-300'
                  : 'border-slate-200 dark:border-[#23293a] text-slate-600 dark:text-slate-300 hover:bg-slate-100 dark:hover:bg-[#1a2030]'
              }`}
            >
              <Filter className="h-3.5 w-3.5" aria-hidden="true" />
              <span>Flagged Only ({flaggedCount}/{totalFlaggedCount})</span>
            </button>
          </div>
        </div>

        {/* Scrollable bubble cards */}
        <div className="flex-1 overflow-y-auto p-3.5 space-y-3">
          {visibleBubbles.length === 0 ? (
            <div className="py-12 text-center text-xs text-slate-500 dark:text-slate-400">
              {flaggedOnly
                ? 'No bubbles flagged for review on this page.'
                : 'No OCR bubbles detected on this page yet. Run OCR or Auto All above.'}
            </div>
          ) : (
            visibleBubbles.map(({ bubble, idx }) => {
              const isSelected = idx === selectedBubbleIdx;
              const isSkipped = Boolean(bubble.skip || bubble.is_sfx);

              return (
                <div
                  key={bubble.id || idx}
                  ref={(el) => {
                    cardRefs.current[idx] = el;
                  }}
                  onClick={() => setSelectedBubbleIdx(idx)}
                  className={`rounded-xl border p-3.5 space-y-2.5 transition-colors ${
                    isSelected
                      ? 'border-violet-500 bg-violet-500/[0.04] dark:bg-violet-500/[0.08]'
                      : 'border-slate-200 dark:border-[#23293a] bg-slate-50/70 dark:bg-[#0f131f]'
                  }`}
                >
                  <div className="flex items-center justify-between gap-2">
                    <div className="flex items-center gap-2 text-xs">
                      <span className="font-mono-tabular font-bold text-slate-900 dark:text-white">
                        #{idx + 1}
                      </span>
                      {bubble.needs_review && (
                        <span className="inline-flex items-center gap-1 text-[11px] font-semibold text-amber-600 dark:text-amber-400">
                          <AlertTriangle className="h-3 w-3" aria-hidden="true" />
                          Needs Review
                        </span>
                      )}
                      {bubble.needs_review && bubble.review_reason && (
                        <span
                          dir="auto"
                          title={bubble.review_reason}
                          className="inline-flex items-center px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-700 dark:text-amber-300 text-[10px] font-medium max-w-[260px] truncate"
                        >
                          {bubble.review_reason}
                        </span>
                      )}
                      {bubble.edited_by === 'user' && (
                        <span className="inline-flex items-center px-1.5 py-0.5 rounded bg-emerald-500/15 text-emerald-700 dark:text-emerald-300 text-[10px] font-semibold">
                          User Edited
                        </span>
                      )}
                      {isSkipped && (
                        <span className="text-[11px] font-semibold text-slate-500 dark:text-slate-400">
                          SFX · Skipped
                        </span>
                      )}
                      {typeof bubble.confidence === 'number' && (
                        <span className="text-[11px] font-mono-tabular text-slate-400">
                          {Math.round(bubble.confidence * 100)}%
                        </span>
                      )}
                    </div>

                    <div className="flex items-center gap-1">
                      {bubble.needs_review && (
                        <button
                          type="button"
                          onClick={(e) => {
                            e.stopPropagation();
                            updateBubble(idx, { needs_review: false });
                          }}
                          title="Approve translation"
                          aria-label={`Approve bubble ${idx + 1}`}
                          className="p-1.5 rounded-md text-emerald-600 dark:text-emerald-400 hover:bg-emerald-500/10 transition-colors"
                        >
                          <Check className="h-3.5 w-3.5" />
                        </button>
                      )}
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          updateBubble(idx, { is_sfx: !isSkipped, skip: !isSkipped });
                        }}
                        title="Toggle SFX (Skip typesetting)"
                        aria-label={`Mark bubble ${idx + 1} as SFX`}
                        className={`inline-flex items-center gap-1 px-2 py-1 rounded-md text-[11px] font-medium transition-colors ${
                          isSkipped
                            ? 'bg-slate-200 dark:bg-[#23293a] text-slate-800 dark:text-slate-200'
                            : 'text-slate-500 hover:bg-slate-200/70 dark:hover:bg-[#1e2436]'
                        }`}
                      >
                        <VolumeX className="h-3 w-3" aria-hidden="true" />
                        <span>SFX</span>
                      </button>
                      <button
                        type="button"
                        onClick={(e) => {
                          e.stopPropagation();
                          deleteBubble(idx);
                        }}
                        title="Delete bubble"
                        aria-label={`Delete bubble ${idx + 1}`}
                        className="p-1.5 rounded-md text-slate-400 hover:text-rose-500 hover:bg-rose-500/10 transition-colors"
                      >
                        <Trash2 className="h-3.5 w-3.5" />
                      </button>
                    </div>
                  </div>

                  {/* Original OCR text (editable for dataset ground truth) */}
                  <div>
                    <label
                      htmlFor={`ocr-${activePageIdx}-${idx}`}
                      className="block text-[10px] font-semibold text-slate-500 dark:text-slate-400 mb-1"
                    >
                      Original OCR (Ground Truth)
                    </label>
                    <input
                      id={`ocr-${activePageIdx}-${idx}`}
                      type="text"
                      value={bubble.text}
                      onChange={(e) => updateBubble(idx, { text: e.target.value })}
                      className="w-full px-2.5 py-1.5 text-xs rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-800 dark:text-slate-200 focus:outline-none focus:ring-2 focus:ring-indigo-500/40"
                    />
                  </div>

                  {/* Arabic RTL Translation textarea */}
                  <div>
                    <label
                      htmlFor={`ar-${activePageIdx}-${idx}`}
                      className="block text-[10px] font-semibold text-slate-500 dark:text-slate-400 mb-1"
                    >
                      Arabic Translation (RTL · Cairo)
                    </label>
                    <textarea
                      id={`ar-${activePageIdx}-${idx}`}
                      ref={(el) => {
                        textareaRefs.current[idx] = el;
                      }}
                      dir="rtl"
                      rows={2}
                      disabled={isSkipped}
                      value={bubble.translation}
                      onChange={(e) => updateBubble(idx, { translation: e.target.value })}
                      placeholder="اكتب الترجمة العربية هنا..."
                      className="w-full px-3 py-2 text-sm leading-relaxed font-arabic rounded-lg border border-slate-200 dark:border-[#23293a] bg-white dark:bg-[#0b0d14] text-slate-900 dark:text-white placeholder:text-slate-400 focus:outline-none focus:ring-2 focus:ring-violet-500/40 disabled:opacity-45"
                    />
                  </div>
                </div>
              );
            })
          )}
        </div>

        {/* Sticky Footer Save & Re-Typeset CTA */}
        <div className="px-4 py-3 border-t border-slate-200 dark:border-[#23293a] bg-slate-50/80 dark:bg-[#10141f] flex items-center justify-between gap-3 shrink-0">
          <span
            className={`text-[11px] font-semibold truncate ${
              saveError
                ? 'text-rose-600 dark:text-rose-400'
                : dirty
                  ? 'text-amber-600 dark:text-amber-300'
                  : 'text-emerald-600 dark:text-emerald-400'
            }`}
          >
            {saveError
              ? saveError
              : dirty
                ? 'Unsaved changes — save before leaving'
                : 'Saved · Synced with page preview'}
          </span>
          <button
            type="button"
            onClick={handleSaveReTypeset}
            disabled={savingPage}
            className="inline-flex items-center gap-2 px-4 py-2 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-semibold shadow-sm shadow-indigo-500/25 disabled:opacity-50 transition-colors whitespace-nowrap"
          >
            {savingPage ? (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            ) : (
              <RefreshCw className="h-3.5 w-3.5" />
            )}
            <span>Save & Re-Typeset Page</span>
          </button>
        </div>
      </div>
    </div>
  );
}
