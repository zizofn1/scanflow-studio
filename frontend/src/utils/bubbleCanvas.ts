import type { OcrBubble } from '../types/scanflow';

export interface DisplayRect {
  x: number;
  y: number;
  w: number;
  h: number;
}

/**
 * Maps a natural-pixel bubble_box [x1, y1, x2, y2] to displayed canvas CSS pixels.
 */
export function scaleBubbleBox(
  box: [number, number, number, number],
  naturalWidth: number,
  naturalHeight: number,
  displayWidth: number,
  displayHeight: number
): DisplayRect {
  if (naturalWidth <= 0 || naturalHeight <= 0) {
    return { x: 0, y: 0, w: 0, h: 0 };
  }
  const sx = displayWidth / naturalWidth;
  const sy = displayHeight / naturalHeight;
  const [x1, y1, x2, y2] = box;
  return {
    x: x1 * sx,
    y: y1 * sy,
    w: Math.max(4, (x2 - x1) * sx),
    h: Math.max(4, (y2 - y1) * sy),
  };
}

/**
 * Returns the index of the topmost clickable OCR bubble containing point (px, py) in display space,
 * or -1 if no bubble was hit. Prefers smaller/tighter boxes when boxes overlap.
 */
export function hitTestBubble(
  bubbles: OcrBubble[],
  px: number,
  py: number,
  naturalWidth: number,
  naturalHeight: number,
  displayWidth: number,
  displayHeight: number
): number {
  let bestIdx = -1;
  let bestArea = Infinity;

  for (let i = 0; i < bubbles.length; i++) {
    const b = bubbles[i];
    if (!b.bubble_box) continue;
    const rect = scaleBubbleBox(b.bubble_box, naturalWidth, naturalHeight, displayWidth, displayHeight);
    const pad = 4;
    if (
      px >= rect.x - pad &&
      px <= rect.x + rect.w + pad &&
      py >= rect.y - pad &&
      py <= rect.y + rect.h + pad
    ) {
      const area = rect.w * rect.h;
      if (area < bestArea) {
        bestArea = area;
        bestIdx = i;
      }
    }
  }
  return bestIdx;
}

/**
 * Appends or replaces a cache-busting timestamp `?t=...` so browsers immediately reload updated typeset images.
 */
export function withCacheBuster(url: string, timestamp: number = Date.now()): string {
  if (!url) return '';
  if (url.startsWith('data:') || url.startsWith('blob:')) return url;
  const [base, query = ''] = url.split('?');
  const params = new URLSearchParams(query);
  params.set('t', String(timestamp));
  return `${base}?${params.toString()}`;
}

/**
 * Formats seconds into human-readable ETA like "~1m 15s restant" or "~18s restant".
 */
export function formatEta(etaSec: number | null | undefined): string {
  if (etaSec === null || etaSec === undefined || !Number.isFinite(etaSec) || etaSec <= 0) {
    return 'Calcul...';
  }
  const rounded = Math.ceil(etaSec);
  const mins = Math.floor(rounded / 60);
  const secs = rounded % 60;
  if (mins > 0) {
    return `~${mins}m ${secs.toString().padStart(2, '0')}s restant`;
  }
  return `~${secs}s restant`;
}
