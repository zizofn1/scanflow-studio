import type { OcrBubble } from '../types/scanflow';

const loadedImages = new Map<string, Promise<HTMLImageElement>>();

function loadImage(src: string): Promise<HTMLImageElement> {
  const cached = loadedImages.get(src);
  if (cached) return cached;
  const promise = new Promise<HTMLImageElement>((resolve, reject) => {
    const img = new Image();
    img.crossOrigin = 'anonymous';
    img.onload = () => resolve(img);
    img.onerror = (err) => reject(err);
    img.src = src;
  });
  loadedImages.set(src, promise);
  return promise;
}

function wrapLines(ctx: CanvasRenderingContext2D, text: string, maxWidth: number): string[] {
  const words = text.trim().split(/\s+/).filter(Boolean);
  if (words.length === 0) return [];
  const lines: string[] = [];
  let current = words[0];

  for (let i = 1; i < words.length; i++) {
    const testLine = `${current} ${words[i]}`;
    if (ctx.measureText(testLine).width <= maxWidth) {
      current = testLine;
    } else {
      lines.push(current);
      current = words[i];
    }
  }
  lines.push(current);
  return lines;
}

/**
 * Composites comic speech bubbles (Original KR/ZH/EN or Typeset Arabic RTL) directly onto a webtoon page image.
 * Used in Demo/Preview Mode so Original vs AR toggle, Split Curtain, and Save & Re-Typeset Page work live.
 */
export async function renderDemoWebtoonPage(
  baseImageUrl: string,
  bubbles: OcrBubble[],
  mode: 'original' | 'arabic'
): Promise<{ dataUrl: string; width: number; height: number }> {
  if (typeof document === 'undefined') {
    return { dataUrl: baseImageUrl, width: 896, height: 1152 };
  }

  try {
    const img = await loadImage(baseImageUrl);
    const width = img.naturalWidth || 896;
    const height = img.naturalHeight || 1152;
    const canvas = document.createElement('canvas');
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext('2d');
    if (!ctx) return { dataUrl: baseImageUrl, width, height };

    ctx.drawImage(img, 0, 0, width, height);

    for (const bubble of bubbles) {
      if (mode === 'arabic' && (bubble.skip || bubble.is_sfx)) {
        // Draw subtle original SFX text even when skipped
        if (bubble.is_sfx) {
          const [x1, y1, x2, y2] = bubble.bubble_box;
          ctx.save();
          ctx.font = '800 22px "Plus Jakarta Sans", sans-serif';
          ctx.textAlign = 'center';
          ctx.textBaseline = 'middle';
          ctx.lineWidth = 5;
          ctx.strokeStyle = 'rgba(11, 13, 20, 0.85)';
          ctx.fillStyle = '#e0e7ff';
          ctx.strokeText(bubble.text, (x1 + x2) / 2, (y1 + y2) / 2);
          ctx.fillText(bubble.text, (x1 + x2) / 2, (y1 + y2) / 2);
          ctx.restore();
        }
        continue;
      }

      const [x1, y1, x2, y2] = bubble.bubble_box;
      const bw = Math.max(80, x2 - x1);
      const bh = Math.max(52, y2 - y1);
      const cx = x1 + bw / 2;
      const cy = y1 + bh / 2;

      if (bubble.is_sfx) {
        ctx.save();
        ctx.font = '800 24px "Plus Jakarta Sans", sans-serif';
        ctx.textAlign = 'center';
        ctx.textBaseline = 'middle';
        ctx.lineWidth = 6;
        ctx.strokeStyle = 'rgba(11, 13, 20, 0.88)';
        ctx.fillStyle = '#f4f7ff';
        ctx.strokeText(bubble.text, cx, cy);
        ctx.fillText(bubble.text, cx, cy);
        ctx.restore();
        continue;
      }

      // Draw crisp comic speech bubble ellipse
      ctx.save();
      ctx.beginPath();
      ctx.ellipse(cx, cy, bw / 2, bh / 2, 0, 0, Math.PI * 2);
      ctx.shadowColor = 'rgba(0, 0, 0, 0.38)';
      ctx.shadowBlur = 10;
      ctx.shadowOffsetY = 3;
      ctx.fillStyle = mode === 'arabic' ? '#ffffff' : '#fafbff';
      ctx.fill();
      ctx.shadowColor = 'transparent';
      ctx.lineWidth = 2.6;
      ctx.strokeStyle = '#101423';
      ctx.stroke();

      const textToRender = mode === 'arabic' ? (bubble.translation || bubble.text) : bubble.text;
      const isArabic = mode === 'arabic';
      const fontSize = Math.max(15, Math.min(22, Math.round(bw * 0.11)));

      ctx.direction = isArabic ? 'rtl' : 'ltr';
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillStyle = '#0d101b';
      ctx.font = isArabic
        ? `700 ${fontSize}px "Cairo", "Tajawal", sans-serif`
        : `700 ${fontSize}px "Plus Jakarta Sans", sans-serif`;

      const lines = wrapLines(ctx, textToRender, bw * 0.74);
      const lineHeight = fontSize * (isArabic ? 1.38 : 1.28);
      const startY = cy - ((lines.length - 1) * lineHeight) / 2;
      lines.forEach((line, idx) => {
        ctx.fillText(line, cx, startY + idx * lineHeight);
      });
      ctx.restore();
    }

    return { dataUrl: canvas.toDataURL('image/jpeg', 0.9), width, height };
  } catch {
    return { dataUrl: baseImageUrl, width: 896, height: 1152 };
  }
}

/**
 * Generates a realistic bubble crop image for the OCR Dataset Studio from an artwork + bubble_box.
 */
export async function renderDemoBubbleCrop(
  baseImageUrl: string,
  bubble: OcrBubble
): Promise<string> {
  if (typeof document === 'undefined') return baseImageUrl;
  try {
    const rendered = await renderDemoWebtoonPage(baseImageUrl, [bubble], 'original');
    const fullImg = await loadImage(rendered.dataUrl);
    const [x1, y1, x2, y2] = bubble.bubble_box;
    const pad = 12;
    const sx = Math.max(0, x1 - pad);
    const sy = Math.max(0, y1 - pad);
    const sw = Math.min(fullImg.naturalWidth - sx, x2 - x1 + pad * 2);
    const sh = Math.min(fullImg.naturalHeight - sy, y2 - y1 + pad * 2);

    const canvas = document.createElement('canvas');
    canvas.width = Math.max(120, Math.round(sw));
    canvas.height = Math.max(64, Math.round(sh));
    const ctx = canvas.getContext('2d');
    if (!ctx) return baseImageUrl;
    ctx.drawImage(fullImg, sx, sy, sw, sh, 0, 0, canvas.width, canvas.height);
    return canvas.toDataURL('image/jpeg', 0.88);
  } catch {
    return baseImageUrl;
  }
}
