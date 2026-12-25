import type {
  AutoSeriesCategoryUpdateResponse,
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  DatasetCategoryProgressResponse,
  DatasetStats,
  ImagesIntegrity,
  SeriesFlaggedResponse,
  SyncManualEditsResponse,
} from '../types/scanflow';
import {
  API_BASE,
  apiRequest,
  jsonInit,
  readJsonDetailError,
  resolveBackendUrl,
} from './http';

export async function fetchCaptures(signal?: AbortSignal): Promise<CaptureSummary[]> {
  let res: Response;
  try {
    res = await apiRequest('/api/captures', { signal }, 20000);
  } catch (err) {
    const target = API_BASE || (typeof window !== 'undefined' ? window.location.origin : 'http://127.0.0.1:8000');
    const detail = err instanceof Error && err.name === 'AbortError' ? 'délai dépassé' : (err instanceof Error ? err.message : 'erreur réseau');
    throw new Error(`Impossible de contacter le backend local (${target}) — ${detail}`);
  }
  if (!res.ok) {
    throw new Error(`Erreur backend lors du chargement de la bibliothèque (HTTP ${res.status})`);
  }
  const data = await res.json();
  return (data.chapters || []).map((c: CaptureSummary) => ({
    ...c,
    cover_url: resolveBackendUrl(c.cover_url),
  }));
}

export async function fetchCaptureDetail(folder: string, signal?: AbortSignal): Promise<CaptureDetail> {
  const res = await apiRequest(`/api/captures/${encodeURIComponent(folder)}`, { signal }, 5000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data: CaptureDetail = await res.json();
  return {
    ...data,
    images: (data.images || []).map((img) => ({
      ...img,
      url: resolveBackendUrl(img.url),
      debug_url: img.debug_url ? resolveBackendUrl(img.debug_url) : undefined,
      translated_url: img.translated_url ? resolveBackendUrl(img.translated_url) : undefined,
    })),
    ocr_pages: Array.isArray(data.ocr_pages) ? data.ocr_pages : [],
    translated_pages: Array.isArray(data.translated_pages) ? data.translated_pages : [],
  };
}

export async function deleteCapture(folder: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(`/api/captures/${encodeURIComponent(folder)}`, { method: 'DELETE' });
  if (!res.ok) throw new Error(`Failed to delete ${folder}`);
  return { ok: true };
}

export async function resetCapturePipeline(folder: string): Promise<{
  ok: boolean;
  folder: string;
  pipeline_state: 'clean';
  removed_artifacts: string[];
  preserved_images: number;
  preserved_cover: boolean;
}> {
  const res = await apiRequest(
    `/api/captures/${encodeURIComponent(folder)}/reset-pipeline`,
    { method: 'POST' },
    30000
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Reset failed (${res.status})`);
  }
  return res.json();
}

export async function importChapterToWorkspace(payload: {
  title: string;
  url: string;
  lang: string;
  series: string;
  chapter: string;
  category?: string;
  cover_url?: string;
  referer?: string;
  images: Array<{ url?: string; data_url?: string }>;
}): Promise<{
  ok: boolean;
  folder: string;
  requested_count?: number;
  saved_count?: number;
  failed_count?: number;
  images_integrity?: ImagesIntegrity;
  capture: CaptureSummary;
}> {
  const res = await apiRequest('/api/chapters/import', jsonInit('POST', payload));
  if (!res.ok) {
    const headerCode = (res.headers?.get('X-Import-Error-Code') || '').trim();
    const err = await readJsonDetailError(res, `Import failed (${res.status})`) as Error & {
      status?: number;
      code?: string;
    };
    err.status = res.status;
    if (
      headerCode === 'cdn_blocked' ||
      res.status === 502 ||
      res.status === 403 ||
      /cdn_blocked|failed to download/i.test(err.message)
    ) {
      err.code = headerCode || 'cdn_blocked';
    }
    throw err;
  }
  const data = await res.json();
  return data;
}

export async function reimportChapterImages(
  folder: string,
  payload: {
    images: string[];
    referer?: string;
    chapter_url?: string;
    cover_url?: string;
  }
): Promise<{
  ok: boolean;
  folder: string;
  requested_count: number;
  saved_count: number;
  failed_count: number;
  images_integrity: ImagesIntegrity;
  has_prev_translations: boolean;
}> {
  const res = await apiRequest(
    `/api/captures/${encodeURIComponent(folder)}/reimport-images`,
    jsonInit('POST', payload),
    120000
  );
  if (!res.ok) {
    const headerCode = (res.headers?.get('X-Import-Error-Code') || '').trim();
    const err = await readJsonDetailError(res, `Re-import failed (${res.status})`) as Error & {
      status?: number;
      code?: string;
    };
    err.status = res.status;
    if (
      headerCode === 'cdn_blocked' ||
      res.status === 502 ||
      res.status === 403 ||
      /cdn_blocked|failed to download/i.test(err.message)
    ) {
      err.code = headerCode || 'cdn_blocked';
    }
    throw err;
  }
  return res.json();
}

export async function saveBubbles(folder: string, pages: CapturePageData[]): Promise<{ ok: boolean }> {
  const res = await apiRequest(
    `/api/captures/${encodeURIComponent(folder)}/bubbles`,
    jsonInit('PUT', { pages })
  );
  if (!res.ok) throw new Error(`Failed saving bubbles (${res.status})`);
  return { ok: true };
}

export async function lockAllCaptures(): Promise<{ ok: boolean; locked_chapters: number }> {
  const res = await apiRequest('/api/captures/lock-all', { method: 'POST' });
  if (!res.ok) throw new Error(`Lock failed (${res.status})`);
  return res.json();
}

export async function fetchSeriesCover(
  series: string,
  folders: string[]
): Promise<{ ok: boolean; matched_title?: string; updated: number; cover_url: string }> {
  const res = await apiRequest('/api/series/fetch-cover', jsonInit('POST', { series, folders }));
  if (!res.ok) {
    throw await readJsonDetailError(res, `Cover fetch failed (${res.status})`);
  }
  return res.json();
}

export async function confirmChapterRead(
  folder: string,
  markPreviousOnly = false,
  read = true
): Promise<{ ok: boolean; read?: boolean; confirmed?: string[]; unmarked?: string[]; error?: string }> {
  try {
    const res = await apiRequest(
      `/api/captures/${encodeURIComponent(folder)}/confirm-read?mark_previous_only=${markPreviousOnly ? 'true' : 'false'}&read=${read ? 'true' : 'false'}`,
      { method: 'POST' }
    );
    if (!res.ok) {
      const err = await readJsonDetailError(res, `HTTP ${res.status}`);
      console.error('[confirmChapterRead] Failed:', folder, err.message);
      return { ok: false, error: err.message };
    }
    return res.json();
  } catch (err) {
    const msg = err instanceof Error ? err.message : 'Erreur réseau';
    console.error('[confirmChapterRead] Error:', folder, msg);
    return { ok: false, error: msg };
  }
}

// --- OCR Dataset ---
export async function fetchDatasetStats(): Promise<DatasetStats> {
  const res = await apiRequest('/api/dataset/stats', {}, 5000);
  if (!res.ok) throw new Error(`Dataset stats failed (${res.status})`);
  const data = await res.json();
  const rawSamples = Array.isArray(data.samples) ? data.samples : [];
  const samples: DatasetStats['samples'] = rawSamples.map((s: Record<string, unknown>) => {
    const rawText = String(s.ground_truth ?? s.text ?? s.ocr_text ?? '');
    const rawScript = String(s.script ?? '').toLowerCase();
    const rawLang = String(s.lang ?? '').toUpperCase();
    const derivedLang: DatasetStats['samples'][number]['lang'] =
      rawLang === 'KR' || rawLang === 'ZH' || rawLang === 'EN'
        ? rawLang
        : rawLang === 'CN' || rawScript === 'ch' || rawScript === 'cn' || rawScript === 'zh'
          ? 'ZH'
          : rawScript === 'en' || rawScript === 'eng' || rawScript === 'english'
            ? 'EN'
            : 'KR';
    return {
      id: String(s.id ?? ''),
      folder: String(s.folder ?? ''),
      series: String(s.series ?? ''),
      chapter: String(s.chapter ?? ''),
      category: String(s.category ?? ''),
      lang: derivedLang,
      page_idx: Number(s.page_idx ?? 0),
      crop_url: resolveBackendUrl(String(s.crop_url ?? '')),
      ocr_text: String(s.ocr_text ?? s.text ?? rawText),
      ground_truth: rawText,
      confidence: Number(s.confidence ?? s.score ?? 0),
      verified: Boolean(s.verified ?? false),
      bubble_box: Array.isArray(s.bubble_box) ? (s.bubble_box as [number, number, number, number]) : undefined,
    };
  });
  const byScript = (data.by_script || {}) as Record<string, number>;
  const byLangRaw = (data.by_lang || {}) as Record<string, number>;
  const chapters = Array.isArray(data.chapters) ? data.chapters : [];
  return {
    total_crops: Number(data.total_crops ?? data.rec_samples ?? samples.length),
    total_chapters: Number(data.total_chapters ?? chapters.length),
    verified_count: Number(data.verified_count ?? samples.filter((s) => s.verified).length),
    by_lang: {
      KR: Number(byLangRaw.KR ?? byScript.korean ?? 0),
      CN: Number(byLangRaw.CN ?? byScript.ch ?? 0),
      EN: Number(byLangRaw.EN ?? byScript.en ?? 0),
    },
    chapters,
    samples,
  };
}

export async function updateChapterCategory(
  folder: string,
  category: string
): Promise<{ ok: boolean; folder: string; category: string }> {
  const res = await apiRequest(
    `/api/captures/${encodeURIComponent(folder)}/category`,
    jsonInit('PUT', { category })
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Category update failed (${res.status})`);
  }
  return res.json();
}

export async function updateSeriesCategory(
  series: string,
  category: string,
  applyToChapters = true
): Promise<{ ok: boolean; series: string; category: string; updated_chapters: number }> {
  const res = await apiRequest(
    '/api/library/series/category',
    jsonInit('PUT', { series, category, apply_to_chapters: applyToChapters })
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Series category update failed (${res.status})`);
  }
  return res.json();
}

export async function fetchDatasetCategoryProgress(): Promise<DatasetCategoryProgressResponse> {
  const res = await apiRequest('/api/dataset/category-progress', {}, 10000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Category progress failed (${res.status})`);
  }
  return res.json();
}

export async function updateAutoSeriesCategory(payload: {
  dir_rels?: string[];
  series_keys?: string[];
  category: string;
}): Promise<AutoSeriesCategoryUpdateResponse> {
  const res = await apiRequest(
    '/api/dataset/auto-series/category',
    jsonInit('PUT', {
      dir_rels: payload.dir_rels ?? [],
      series_keys: payload.series_keys ?? [],
      category: payload.category,
    }),
    30000
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Auto series category update failed (${res.status})`);
  }
  return res.json();
}

export async function collectChapterToDataset(folder: string): Promise<{ ok: boolean }> {
  const res = await apiRequest('/api/dataset/collect', jsonInit('POST', { folder }));
  if (!res.ok) throw new Error(`Collect failed (${res.status})`);
  return { ok: true };
}

export async function syncManualEditsToDataset(): Promise<SyncManualEditsResponse> {
  const res = await apiRequest('/api/dataset/sync-edits', { method: 'POST' }, 15000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Sync manual edits failed (${res.status})`);
  }
  return res.json();
}

export async function fetchSeriesFlagged(
  folders: string[],
  signal?: AbortSignal
): Promise<SeriesFlaggedResponse> {
  if (folders.length === 0) {
    return { ok: true, total_flagged: 0, chapters: {} };
  }
  const qs = new URLSearchParams({ folders: folders.join(',') });
  const res = await apiRequest(`/api/series/flagged?${qs.toString()}`, { signal }, 8000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Flagged check failed (${res.status})`);
  }
  return res.json();
}

export async function updateDatasetSample(id: string, groundTruth: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(
    `/api/dataset/samples/${encodeURIComponent(id)}`,
    jsonInit('PUT', { text: groundTruth, ground_truth: groundTruth, verified: true })
  );
  if (!res.ok) throw new Error(`Sample update failed (${res.status})`);
  return { ok: true };
}

export async function deleteDatasetSample(id: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(`/api/dataset/samples/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(`Sample delete failed (${res.status})`);
  return { ok: true };
}

export function getDatasetExportUrl(): string {
  return `${API_BASE}/api/dataset/export`;
}

export type ExportFormat = 'cbz' | 'pdf' | 'zip';
export type ExportMode = 'translated' | 'raw';
export type ExportOrder = 'asc' | 'desc';

export function getChapterExportUrl(
  folder: string,
  format: 'cbz' | 'pdf' = 'cbz',
  mode: ExportMode = 'translated'
): string {
  const qs = new URLSearchParams({ format, mode });
  return `${API_BASE}/api/captures/${encodeURIComponent(folder)}/export?${qs.toString()}`;
}

export function getSeriesExportUrl(opts: {
  folders: string[];
  series: string;
  format?: ExportFormat;
  mode?: ExportMode;
  order?: ExportOrder;
}): string {
  const qs = new URLSearchParams({
    folders: opts.folders.join(','),
    series: opts.series,
    format: opts.format ?? 'cbz',
    mode: opts.mode ?? 'translated',
    order: opts.order ?? 'asc',
  });
  return `${API_BASE}/api/series/export?${qs.toString()}`;
}

export function getCaptureThumbUrl(url?: string, width = 360): string {
  if (!url) return '';
  if (
    url.startsWith('data:') ||
    url.startsWith('blob:') ||
    url.startsWith('/src/assets/')
  ) {
    return url;
  }

  let pathAndQuery = url;
  if (API_BASE && url.startsWith(API_BASE)) {
    pathAndQuery = url.slice(API_BASE.length);
  } else if (url.startsWith('http://') || url.startsWith('https://')) {
    return url;
  }

  // Never rewrite proxy-img or 0-chapter series-cover URLs
  if (!pathAndQuery.startsWith('/captures/')) {
    return url;
  }

  const qIdx = pathAndQuery.indexOf('?');
  const pathOnly = qIdx >= 0 ? pathAndQuery.slice(0, qIdx) : pathAndQuery;
  const rawQuery = qIdx >= 0 ? pathAndQuery.slice(qIdx + 1) : '';
  const parts = pathOnly.slice('/captures/'.length).split('/');
  if (parts.length < 2) return url;

  const folder = parts[0];
  const subpathRaw = parts.slice(1).join('/');
  if (!folder || !subpathRaw || subpathRaw === 'thumb') {
    return url;
  }

  let decodedSubpath = subpathRaw;
  try {
    decodedSubpath = decodeURIComponent(subpathRaw);
  } catch {
    decodedSubpath = subpathRaw;
  }

  const clampedW = Math.max(64, Math.min(1200, Math.round(width)));
  const qs = new URLSearchParams({ w: String(clampedW), subpath: decodedSubpath });
  if (rawQuery) {
    const incoming = new URLSearchParams(rawQuery);
    const t = incoming.get('t');
    if (t) qs.set('t', t);
  }
  return `${API_BASE}/captures/${folder}/thumb?${qs.toString()}`;
}
