import type {
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  DatasetStats,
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
    res = await apiRequest('/api/captures', { signal }, 8000);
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

export async function fetchCaptureDetail(folder: string): Promise<CaptureDetail> {
  const res = await apiRequest(`/api/captures/${encodeURIComponent(folder)}`, {}, 5000);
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

export async function importChapterToWorkspace(payload: {
  title: string;
  url: string;
  lang: string;
  series: string;
  chapter: string;
  cover_url?: string;
  images: Array<{ url?: string; data_url?: string }>;
}): Promise<{ ok: boolean; folder: string; capture: CaptureSummary }> {
  const res = await apiRequest('/api/chapters/import', jsonInit('POST', payload));
  if (!res.ok) throw new Error(`Import failed (${res.status})`);
  const data = await res.json();
  return data;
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
  return {
    ...data,
    samples: (data.samples || []).map((s: DatasetStats['samples'][number]) => ({
      ...s,
      crop_url: resolveBackendUrl(s.crop_url),
    })),
  };
}

export async function collectChapterToDataset(folder: string): Promise<{ ok: boolean }> {
  const res = await apiRequest('/api/dataset/collect', jsonInit('POST', { folder }));
  if (!res.ok) throw new Error(`Collect failed (${res.status})`);
  return { ok: true };
}

export async function updateDatasetSample(id: string, groundTruth: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(
    `/api/dataset/samples/${encodeURIComponent(id)}`,
    jsonInit('PUT', { ground_truth: groundTruth, verified: true })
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
