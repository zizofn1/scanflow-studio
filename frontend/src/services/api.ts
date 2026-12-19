import type {
  AppSettings,
  AutoGlossaryDraftResponse,
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  CapturesDiskUsage,
  CatalogTagEntry,
  DatasetStats,
  GlossaryData,
  GlossaryEntryValue,
  HealthStatus,
  MangaChaptersResponse,
  MangaSearchResponse,
  MangaSearchResult,
  PipelineJobEvent,
  PipelineRequest,
  PurgeExecuteResponse,
  PurgePreviewResponse,
  SearchSource,
  SettingsResponse,
  SitesHealthResponse,
} from '../types/scanflow';
import { withCacheBuster } from '../utils/bubbleCanvas';
import { toPipelineLang } from '../utils/lang';

export const API_BASE =
  typeof window !== 'undefined' && window.location.port === '8000'
    ? ''
    : 'http://127.0.0.1:8000';

function resolveBackendUrl(url?: string): string {
  if (!url) return '';
  if (url.startsWith('http://') || url.startsWith('https://') || url.startsWith('data:') || url.startsWith('blob:')) {
    return url;
  }
  if (url.startsWith('/src/assets/')) {
    return url;
  }
  return `${API_BASE}${url.startsWith('/') ? '' : '/'}${url}`;
}

async function fetchWithTimeout(url: string, init: RequestInit = {}, timeoutMs = 2400): Promise<Response> {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
  }
}

export async function checkHealth(): Promise<HealthStatus> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/health`, { method: 'GET' }, 5000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return {
      online: true,
      bridgeOnline: data.status === 'ok',
      llamaOnline: Boolean(data.llama_online),
      llamaModel: String(data.llama_model || ''),
      llamaSlots: Number(data.llama_slots || 0),
      capturesCount: Number(data.captures_count || 0),
      lastChecked: Date.now(),
    };
  } catch {
    return {
      online: false,
      bridgeOnline: false,
      llamaOnline: false,
      capturesCount: 0,
      lastChecked: Date.now(),
    };
  }
}

export async function fetchCaptures(): Promise<CaptureSummary[]> {
  let res: Response;
  try {
    res = await fetchWithTimeout(`${API_BASE}/api/captures`, {}, 8000);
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
  const res = await fetchWithTimeout(`${API_BASE}/api/captures/${encodeURIComponent(folder)}`, {}, 5000);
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
  const res = await fetch(`${API_BASE}/api/captures/${encodeURIComponent(folder)}`, { method: 'DELETE' });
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
  const res = await fetch(`${API_BASE}/api/chapters/import`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Import failed (${res.status})`);
  const data = await res.json();
  return data;
}

export async function saveBubbles(folder: string, pages: CapturePageData[]): Promise<{ ok: boolean }> {
  const res = await fetch(`${API_BASE}/api/captures/${encodeURIComponent(folder)}/bubbles`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ pages }),
  });
  if (!res.ok) throw new Error(`Failed saving bubbles (${res.status})`);
  return { ok: true };
}

export async function reTypesetSinglePage(
  folder: string,
  pageIdx: number
): Promise<{ ok: boolean; rendered: Array<{ page_idx: number; url: string; time_sec: number }> }> {
  const res = await fetch(`${API_BASE}/api/typeset/${encodeURIComponent(folder)}/page/${pageIdx}`, {
    method: 'POST',
  });
  if (!res.ok) throw new Error(`Re-typeset failed (${res.status})`);
  const data = await res.json();
  return {
    ...data,
    rendered: (data.rendered || []).map((r: { page_idx: number; url: string; time_sec: number }) => ({
      ...r,
      url: withCacheBuster(resolveBackendUrl(r.url)),
    })),
  };
}

export async function fetchActiveJobs(folder?: string): Promise<PipelineJobEvent[]> {
  try {
    const qs = folder ? `?folder=${encodeURIComponent(folder)}` : '';
    const res = await fetchWithTimeout(`${API_BASE}/api/jobs/active${qs}`, {}, 4000);
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.jobs) ? data.jobs : [];
  } catch {
    return [];
  }
}

export async function startPipelineJob(req: PipelineRequest): Promise<{ ok: boolean; job_id: string }> {
  const res = await fetch(`${API_BASE}/api/jobs/pipeline`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!res.ok) throw new Error(`Pipeline start failed (${res.status})`);
  return res.json();
}

export async function cancelPipelineJob(jobId: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
  if (!res.ok) throw new Error(`Cancel failed (${res.status})`);
  return { ok: true };
}

/**
 * Connects to live FastAPI SSE stream (`GET /api/jobs/{job_id}/stream`).
 */
export function subscribeToPipelineJob(
  jobId: string,
  _req: PipelineRequest,
  onEvent: (event: PipelineJobEvent) => void,
  onError?: (err: string) => void
): () => void {
  const es = new EventSource(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/stream`);
  es.onmessage = (msg) => {
    try {
      const parsed: PipelineJobEvent = JSON.parse(msg.data);
      const normalized: PipelineJobEvent = {
        ...parsed,
        completed_pages: (parsed.completed_pages || []).map((p) => ({
          ...p,
          url: withCacheBuster(resolveBackendUrl(p.url)),
        })),
      };
      onEvent(normalized);
      if (normalized.status !== 'running') {
        es.close();
      }
    } catch {
      // Ignore malformed SSE heartbeats
    }
  };
  es.onerror = () => {
    es.close();
    onError?.('Connexion SSE interrompue avec le pont local.');
  };
  return () => es.close();
}

export async function runBatchOcr(folders: string[]): Promise<{ ok: boolean; count: number }> {
  const res = await fetch(`${API_BASE}/api/ocr/batch`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folders, lang: 'auto', auto_stitch: true }),
  });
  if (!res.ok) throw new Error(`Batch OCR failed (${res.status})`);
  return res.json();
}

export async function searchMangaOnline(
  query: string,
  source: SearchSource | string
): Promise<MangaSearchResponse> {
  const params = new URLSearchParams({ q: query, source });
  const res = await fetchWithTimeout(`${API_BASE}/api/manga/search?${params.toString()}`, {}, 20000);
  if (!res.ok) throw new Error(`Search failed (${res.status})`);
  const data = await res.json();
  return {
    ...data,
    results: (data.results || []).map((r: MangaSearchResult) => ({
      ...r,
      cover: r.cover
        ? r.cover.startsWith('/proxy-img')
          ? resolveBackendUrl(r.cover)
          : `${API_BASE}/proxy-img?url=${encodeURIComponent(r.cover)}&referer=${encodeURIComponent(r.url)}`
        : '',
    })),
    source_status: data.source_status || undefined,
  };
}

export async function fetchMangaChapters(
  series: MangaSearchResult,
  options?: { refresh?: boolean; maxPages?: number }
): Promise<MangaChaptersResponse> {
  const params = new URLSearchParams({
    url: series.url,
    max_pages: String(options?.maxPages ?? 5),
  });
  if (options?.refresh) {
    params.set('refresh', 'true');
  }
  const res = await fetchWithTimeout(`${API_BASE}/api/manga/chapters?${params.toString()}`, {}, 45000);
  if (!res.ok) throw new Error(`Chapters fetch failed (${res.status})`);
  return res.json();
}

export async function saveCachedMangaChapters(payload: {
  url: string;
  title?: string;
  synopsis?: string;
  description?: string;
  chapters: MangaChaptersResponse['chapters'];
  source?: string;
}): Promise<{ ok: boolean; cached?: boolean; total?: number; expires_at?: number }> {
  const res = await fetch(`${API_BASE}/api/manga/chapters/cache`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!res.ok) throw new Error(`Chapters cache write failed (${res.status})`);
  return res.json();
}

export async function fetchCachedMangaChapters(
  url: string
): Promise<{ ok: boolean; hit: boolean } & Partial<MangaChaptersResponse>> {
  const params = new URLSearchParams({ url });
  const res = await fetchWithTimeout(`${API_BASE}/api/manga/chapters/cache?${params.toString()}`, {}, 4000);
  if (!res.ok) throw new Error(`Chapters cache read failed (${res.status})`);
  return res.json();
}

export async function extractChapterUrl(
  url: string
): Promise<{ ok: boolean; title: string; images: string[]; cloudflare_blocked?: boolean }> {
  const res = await fetchWithTimeout(`${API_BASE}/extract?url=${encodeURIComponent(url)}`, {}, 45000);
  if (res.status === 403 || res.status === 503) {
    return { ok: false, title: '', images: [], cloudflare_blocked: true };
  }
  if (!res.ok) throw new Error(`Extract failed (${res.status})`);
  const data = await res.json();
  const rawList: Array<string | { url?: string }> =
    (Array.isArray(data.images) && data.images.length > 0 && data.images) ||
    (Array.isArray(data.dom_images) && data.dom_images.length > 0 && data.dom_images) ||
    (Array.isArray(data.intercepted_images) && data.intercepted_images) ||
    [];
  const seenImgs = new Set<string>();
  const normalized: string[] = [];
  for (const item of rawList) {
    const u = typeof item === 'string' ? item : item?.url || '';
    if (u && !seenImgs.has(u)) {
      seenImgs.add(u);
      normalized.push(u);
    }
  }
  return {
    ok: true,
    title: data.title || url,
    images: normalized.map((u: string) =>
      `${API_BASE}/proxy-img?url=${encodeURIComponent(u)}&referer=${encodeURIComponent(url)}`
    ),
    cloudflare_blocked: Boolean(data.cloudflare_blocked),
  };
}

// --- Glossaries ---
export async function fetchGlossarySeries(): Promise<string[]> {
  const res = await fetchWithTimeout(`${API_BASE}/api/glossaries`, {}, 4000);
  if (!res.ok) throw new Error(`Failed loading glossaries (${res.status})`);
  const data = await res.json();
  return data.series || [];
}

export async function fetchGlossary(series: string): Promise<GlossaryData> {
  const res = await fetchWithTimeout(`${API_BASE}/api/glossaries/${encodeURIComponent(series)}`, {}, 4000);
  if (!res.ok) return { series, entries: {} };
  return res.json();
}

export async function saveGlossary(
  series: string,
  entries: Record<string, GlossaryEntryValue>,
  isPrivate?: boolean
): Promise<{ ok: boolean }> {
  const body: { entries: Record<string, GlossaryEntryValue>; private?: boolean } = { entries };
  if (isPrivate !== undefined) body.private = isPrivate;
  const res = await fetch(`${API_BASE}/api/glossaries/${encodeURIComponent(series)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw new Error(`Failed saving glossary (${res.status})`);
  return { ok: true };
}

// --- OCR Dataset ---
export async function fetchDatasetStats(): Promise<DatasetStats> {
  const res = await fetchWithTimeout(`${API_BASE}/api/dataset/stats`, {}, 5000);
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
  const res = await fetch(`${API_BASE}/api/dataset/collect`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder }),
  });
  if (!res.ok) throw new Error(`Collect failed (${res.status})`);
  return { ok: true };
}

export async function updateDatasetSample(id: string, groundTruth: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${API_BASE}/api/dataset/samples/${encodeURIComponent(id)}`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ ground_truth: groundTruth, verified: true }),
  });
  if (!res.ok) throw new Error(`Sample update failed (${res.status})`);
  return { ok: true };
}

export async function deleteDatasetSample(id: string): Promise<{ ok: boolean }> {
  const res = await fetch(`${API_BASE}/api/dataset/samples/${encodeURIComponent(id)}`, {
    method: 'DELETE',
  });
  if (!res.ok) throw new Error(`Sample delete failed (${res.status})`);
  return { ok: true };
}

export function getDatasetExportUrl(): string {
  return `${API_BASE}/api/dataset/export`;
}

export async function fetchDiscoverSources(): Promise<{
  builtin: Array<{ id: string; label: string }>;
  custom: Array<{ id: string; host: string; origin: string; label: string }>;
}> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/api/discover/sources`, {}, 3000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch {
    return { builtin: [], custom: [] };
  }
}

export async function autoGenerateGlossary(
  series: string,
  folder: string
): Promise<AutoGlossaryDraftResponse> {
  const res = await fetch(`${API_BASE}/api/glossaries/${encodeURIComponent(series)}/auto`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ folder }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Auto glossary failed (${res.status})`);
  }
  return res.json();
}

export async function fetchAllJobs(): Promise<Array<Record<string, unknown>>> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/api/jobs/active?include_recent=true`, {}, 4000);
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.jobs) ? data.jobs : [];
  } catch {
    return [];
  }
}

export async function startSeriesPipelineJob(payload: {
  folders: string[];
  series?: string;
  lang?: string;
  auto_stitch?: boolean;
  resume?: boolean;
}): Promise<{ ok: boolean; job_id: string; total_chapters: number }> {
  const res = await fetch(`${API_BASE}/api/jobs/series-pipeline`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      folders: payload.folders,
      series: payload.series || null,
      lang: toPipelineLang(payload.lang, { allowAuto: true, fallback: 'auto' }),
      auto_stitch: payload.auto_stitch ?? true,
      resume: payload.resume ?? true,
    }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Series Auto All failed (${res.status})`);
  }
  return res.json();
}

export async function lockAllCaptures(): Promise<{ ok: boolean; locked_chapters: number }> {
  const res = await fetch(`${API_BASE}/api/captures/lock-all`, { method: 'POST' });
  if (!res.ok) throw new Error(`Lock failed (${res.status})`);
  return res.json();
}

export async function fetchSeriesCover(
  series: string,
  folders: string[]
): Promise<{ ok: boolean; matched_title?: string; updated: number; cover_url: string }> {
  const res = await fetch(`${API_BASE}/api/series/fetch-cover`, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ series, folders }),
  });
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Cover fetch failed (${res.status})`);
  }
  return res.json();
}

export async function checkSeriesUpdates(
  items: Array<{ series_id: string; series_name: string; url: string; local_max_ch: number }>
): Promise<Record<string, { online_latest_ch: number; local_max_ch: number; has_new: boolean }>> {
  if (!items.length) return {};
  try {
    const res = await fetchWithTimeout(
      `${API_BASE}/api/series/check-updates`,
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ items }),
      },
      12000
    );
    if (!res.ok) return {};
    const data = await res.json();
    return data.updates || {};
  } catch {
    return {};
  }
}

export async function fetchRemoteSeriesChapters(
  series: string,
  chapterUrl?: string
): Promise<MangaChaptersResponse> {
  const params = new URLSearchParams({ series });
  if (chapterUrl) params.set('chapter_url', chapterUrl);
  const res = await fetchWithTimeout(`${API_BASE}/api/series/remote-chapters?${params.toString()}`, {}, 45000);
  if (!res.ok) {
    const err = await res.json().catch(() => ({}));
    throw new Error(err.detail || `Remote chapters failed (${res.status})`);
  }
  return res.json();
}

export async function browseCatalog(params: {
  sites: string[];
  genre: string;
  sort: 'popular' | 'latest';
  page: number;
}): Promise<{ ok: boolean; count: number; results: MangaSearchResult[] }> {
  const qs = new URLSearchParams({
    sites: params.sites.length > 0 ? params.sites.join(',') : 'all',
    genre: params.genre || 'all',
    sort: params.sort || 'popular',
    page: String(params.page || 1),
  });
  const res = await fetchWithTimeout(`${API_BASE}/api/catalog/browse?${qs.toString()}`, {}, 45000);
  if (!res.ok) throw new Error(`Catalog browse failed (${res.status})`);
  return res.json();
}

export async function fetchCatalogTags(): Promise<Record<string, CatalogTagEntry>> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/api/catalog/tags`, {}, 4000);
    if (!res.ok) return {};
    const d = await res.json();
    return d.tags || {};
  } catch {
    return {};
  }
}

export async function setCatalogTag(
  key: string,
  tag: string,
  title?: string,
  url?: string,
  meta?: Omit<CatalogTagEntry, 'tag' | 'title' | 'url' | 'updated_at'>
): Promise<Record<string, CatalogTagEntry>> {
  const res = await fetch(`${API_BASE}/api/catalog/tags`, {
    method: 'PUT',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ key, tag, title, url, ...meta }),
  });
  if (!res.ok) throw new Error(`Tag save failed (${res.status})`);
  const d = await res.json();
  return d.tags || {};
}

export async function pausePipelineJob(jobId: string): Promise<{ ok: boolean; status?: string }> {
  const res = await fetch(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/pause`, { method: 'POST' });
  if (!res.ok) throw new Error(`Pause failed (${res.status})`);
  return res.json();
}

export async function resumePipelineJob(jobId: string): Promise<{ ok: boolean; status?: string; new_job_id?: string }> {
  const res = await fetch(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/resume`, { method: 'POST' });
  if (!res.ok) throw new Error(`Resume failed (${res.status})`);
  return res.json();
}

export async function clearDoneJobs(): Promise<{ ok: boolean }> {
  const res = await fetch(`${API_BASE}/api/jobs/clear-done`, { method: 'POST' });
  if (!res.ok) throw new Error(`Clear failed (${res.status})`);
  return res.json();
}

export async function trackDownloadJob(payload: {
  job_id?: string;
  series?: string;
  folder?: string;
  status?: string;
  message?: string;
  current?: number;
  total?: number;
  pct?: number;
}): Promise<{ ok: boolean; job_id: string }> {
  try {
    const res = await fetch(`${API_BASE}/api/jobs/download-track`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) return { ok: false, job_id: payload.job_id || '' };
    return res.json();
  } catch {
    return { ok: false, job_id: payload.job_id || '' };
  }
}

export async function refreshCatalogTagsMetadata(): Promise<{
  tags: Record<string, CatalogTagEntry>;
  updated: number;
}> {
  const res = await fetch(`${API_BASE}/api/catalog/tags/refresh`, { method: 'POST' });
  if (!res.ok) throw new Error(`Tag refresh failed (${res.status})`);
  const d = await res.json();
  return { tags: d.tags || {}, updated: Number(d.updated || 0) };
}

export async function fetchGDriveStatus(): Promise<{
  installed: boolean;
  has_credentials: boolean;
  authorized: boolean;
  credentials_file?: string | null;
}> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/api/gdrive/status`, {}, 4000);
    if (!res.ok) return { installed: false, has_credentials: false, authorized: false };
    return res.json();
  } catch {
    return { installed: false, has_credentials: false, authorized: false };
  }
}

export async function authorizeGDrive(): Promise<{ ok: boolean; authorized: boolean }> {
  const res = await fetch(`${API_BASE}/api/gdrive/auth`, { method: 'POST' });
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(txt || `Drive auth failed (${res.status})`);
  }
  return res.json();
}

export async function syncCaptureToDrive(
  folder: string,
  force = false
): Promise<{ ok: boolean; verified?: boolean; replaced?: boolean; drive_status?: string; reason?: string }> {
  const res = await fetch(
    `${API_BASE}/api/captures/${encodeURIComponent(folder)}/drive-sync?force=${force ? 'true' : 'false'}`,
    { method: 'POST' }
  );
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(txt || `Drive sync failed (${res.status})`);
  }
  return res.json();
}

export async function confirmChapterRead(
  folder: string,
  markPreviousOnly = false
): Promise<{ ok: boolean; confirmed?: string[] }> {
  try {
    const res = await fetch(
      `${API_BASE}/api/captures/${encodeURIComponent(folder)}/confirm-read?mark_previous_only=${markPreviousOnly ? 'true' : 'false'}`,
      { method: 'POST' }
    );
    if (!res.ok) return { ok: false };
    return res.json();
  } catch {
    return { ok: false };
  }
}

export async function fetchSitesHealth(): Promise<SitesHealthResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/sites/health`, { method: 'GET' }, 8000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function triggerSitesHealthCheck(sites?: string[]): Promise<SitesHealthResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE}/api/sites/health/check`,
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(sites && sites.length > 0 ? { sites } : {}),
    },
    180000
  );
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchSettings(): Promise<SettingsResponse> {
  const res = await fetchWithTimeout(`${API_BASE}/api/settings`, { method: 'GET' }, 10000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function updateSettings(payload: Partial<AppSettings>): Promise<SettingsResponse> {
  const res = await fetchWithTimeout(
    `${API_BASE}/api/settings`,
    {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    },
    10000
  );
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}

export async function fetchStorageStats(): Promise<{ ok: boolean } & CapturesDiskUsage> {
  const res = await fetchWithTimeout(`${API_BASE}/api/settings/storage`, { method: 'GET' }, 15000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function fetchPurgePreview(days?: number): Promise<PurgePreviewResponse> {
  const qs = typeof days === 'number' ? `?days=${encodeURIComponent(String(days))}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/settings/purge-preview${qs}`, { method: 'GET' }, 20000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function executePurge(days?: number): Promise<PurgeExecuteResponse> {
  const qs = typeof days === 'number' ? `?days=${encodeURIComponent(String(days))}` : '';
  const res = await fetchWithTimeout(`${API_BASE}/api/settings/purge-execute${qs}`, { method: 'POST' }, 60000);
  if (!res.ok) {
    const txt = await res.text().catch(() => '');
    throw new Error(txt || `HTTP ${res.status}`);
  }
  return res.json();
}
