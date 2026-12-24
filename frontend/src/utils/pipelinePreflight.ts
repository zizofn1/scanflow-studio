import type { CaptureDetail, CaptureSummary, ChapterPipelineState } from '../types/scanflow';

export interface AutoAllPreflightInfo {
  state: ChapterPipelineState;
  ocrBubbleCount: number;
  translatedBubbleCount: number;
  manualEditCount: number;
  translatedPagesCount: number;
  totalPages: number;
  hasTranslatedVault: boolean;
  hasPrevTranslations: boolean;
  summaryText: string;
}

export type AutoAllDecision = 'run_immediately' | 'prompt_choice';

function countBubbles(detail: CaptureDetail) {
  const ocrPages = Array.isArray(detail.ocr_pages) ? detail.ocr_pages : [];
  const translatedPages = Array.isArray(detail.translated_pages) ? detail.translated_pages : [];

  let ocrBubbleCount =
    typeof detail.ocr_bubble_count === 'number'
      ? detail.ocr_bubble_count
      : ocrPages.reduce((acc, p) => acc + (Array.isArray(p?.bubbles) ? p.bubbles.length : 0), 0);

  let translatedBubbleCount =
    typeof detail.translated_bubble_count === 'number'
      ? detail.translated_bubble_count
      : translatedPages.reduce(
          (acc, p) =>
            acc +
            (Array.isArray(p?.bubbles)
              ? p.bubbles.filter((b) => Boolean((b?.translation || '').trim())).length
              : 0),
          0
        );

  if (ocrBubbleCount === 0 && translatedPages.length > 0 && typeof detail.ocr_bubble_count !== 'number') {
    ocrBubbleCount = translatedPages.reduce(
      (acc, p) => acc + (Array.isArray(p?.bubbles) ? p.bubbles.length : 0),
      0
    );
  }

  const manualSource = translatedPages.length > 0 ? translatedPages : ocrPages;
  const manualEditCount = manualSource.reduce(
    (acc, p) =>
      acc +
      (Array.isArray(p?.bubbles)
        ? p.bubbles.filter((b) => b?.edited_by === 'user').length
        : 0),
    0
  );

  return { ocrBubbleCount, translatedBubbleCount, manualEditCount };
}

function buildSummaryText(info: Omit<AutoAllPreflightInfo, 'summaryText'>): string {
  const parts: string[] = [];
  if (info.translatedPagesCount > 0 && info.totalPages > 0) {
    parts.push(`${info.translatedPagesCount}/${info.totalPages} pages traduites`);
  } else if (info.hasTranslatedVault) {
    parts.push('pages traduites présentes');
  }
  if (info.translatedBubbleCount > 0) {
    parts.push(`${info.translatedBubbleCount} bulles traduites`);
  }
  if (info.ocrBubbleCount > 0 && info.ocrBubbleCount !== info.translatedBubbleCount) {
    parts.push(`${info.ocrBubbleCount} bulles OCR`);
  }
  if (info.hasPrevTranslations) {
    parts.push('sauvegarde précédente détectée');
  }
  if (parts.length === 0) {
    if (info.state === 'completed') return 'Ce chapitre est déjà marqué comme traduit.';
    if (info.state === 'partial') return 'Progression existante détectée sur ce chapitre.';
    return 'Chapitre vierge (aucune donnée OCR ou traduction).';
  }
  return parts.join(' · ');
}

export function inspectChapterForAutoAll(
  chapter: CaptureSummary | null,
  detail?: CaptureDetail | null
): AutoAllPreflightInfo {
  const useDetail = Boolean(detail && (!chapter || detail.folder === chapter.folder));

  if (useDetail && detail) {
    const { ocrBubbleCount, translatedBubbleCount, manualEditCount } = countBubbles(detail);
    const totalPages = detail.images?.length ?? chapter?.image_count ?? 0;
    const translatedPagesCount =
      typeof detail.translated_pages_count === 'number'
        ? detail.translated_pages_count
        : (detail.images || []).filter((img) => Boolean(img.translated_url)).length;
    const hasTranslatedVault = Boolean(
      detail.has_translated_vault ?? detail.has_typeset ?? translatedPagesCount > 0
    );
    const hasPrevTranslations = Boolean(
      detail.has_prev_translations ?? chapter?.has_prev_translations
    );
    const readConfirmed = Boolean(detail.read_confirmed_at ?? chapter?.read_confirmed_at);

    let state: ChapterPipelineState;
    if (
      ocrBubbleCount === 0 &&
      translatedBubbleCount === 0 &&
      !hasTranslatedVault &&
      !hasPrevTranslations
    ) {
      state = 'clean';
    } else if (
      hasTranslatedVault &&
      ((totalPages > 0 && translatedPagesCount >= Math.max(1, Math.floor(totalPages * 0.9))) ||
        readConfirmed)
    ) {
      state = 'completed';
    } else {
      state = 'partial';
    }

    const base = {
      state,
      ocrBubbleCount,
      translatedBubbleCount,
      manualEditCount,
      translatedPagesCount,
      totalPages,
      hasTranslatedVault,
      hasPrevTranslations,
    };
    return { ...base, summaryText: buildSummaryText(base) };
  }

  if (!chapter) {
    const base = {
      state: 'clean' as const,
      ocrBubbleCount: 0,
      translatedBubbleCount: 0,
      manualEditCount: 0,
      translatedPagesCount: 0,
      totalPages: 0,
      hasTranslatedVault: false,
      hasPrevTranslations: false,
    };
    return { ...base, summaryText: buildSummaryText(base) };
  }

  const totalPages = chapter.image_count ?? 0;
  const translatedPagesCount = chapter.translated_pages_count ?? 0;
  const hasTranslatedVault = Boolean(
    chapter.has_translated_vault ?? chapter.has_typeset ?? translatedPagesCount > 0
  );
  const hasPrevTranslations = Boolean(chapter.has_prev_translations);
  const hasOcr = Boolean(chapter.has_ocr);
  const hasTranslation = Boolean(chapter.has_translation);

  let state: ChapterPipelineState;
  if (chapter.pipeline_state) {
    state = chapter.pipeline_state;
  } else if (!hasOcr && !hasTranslation && !hasTranslatedVault && !hasPrevTranslations) {
    state = 'clean';
  } else if (
    hasTranslatedVault &&
    ((totalPages > 0 &&
      (translatedPagesCount === 0 ||
        translatedPagesCount >= Math.max(1, Math.floor(totalPages * 0.9)))) ||
      Boolean(chapter.read_confirmed_at))
  ) {
    state = 'completed';
  } else {
    state = 'partial';
  }

  const base = {
    state,
    ocrBubbleCount: 0,
    translatedBubbleCount: 0,
    manualEditCount: 0,
    translatedPagesCount,
    totalPages,
    hasTranslatedVault,
    hasPrevTranslations,
  };
  return { ...base, summaryText: buildSummaryText(base) };
}

export function decideAutoAllAction(preflight: AutoAllPreflightInfo): AutoAllDecision {
  return preflight.state === 'clean' ? 'run_immediately' : 'prompt_choice';
}
