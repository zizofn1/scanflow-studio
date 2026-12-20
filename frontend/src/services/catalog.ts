import type {
  CatalogTagEntry,
  MangaChaptersResponse,
  MangaSearchResponse,
  MangaSearchResult,
  SearchSource,
  SitesHealthResponse,
} from '../types/scanflow';
import {
  API_BASE,
  apiRequest,
  jsonInit,
  readJsonDetailError,
  resolveBackendUrl,
} from './http';

export async function searchMangaOnline(
  query: string,
  source: SearchSource | string
): Promise<MangaSearchResponse> {
  const params = new URLSearchParams({ q: query, source });
  const res = await apiRequest(`/api/manga/search?${params.toString()}`, {}, 20000);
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
  const res = await apiRequest(`/api/manga/chapters?${params.toString()}`, {}, 45000);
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
  pages_scanned?: number;
}): Promise<{ ok: boolean; cached?: boolean; total?: number; expires_at?: number }> {
  const res = await apiRequest('/api/manga/chapters/cache', jsonInit('POST', payload));
  if (!res.ok) throw new Error(`Chapters cache write failed (${res.status})`);
  return res.json();
}

export async function fetchCachedMangaChapters(
  url: string
): Promise<{ ok: boolean; hit: boolean } & Partial<MangaChaptersResponse>> {
  const params = new URLSearchParams({ url });
  const res = await apiRequest(`/api/manga/chapters/cache?${params.toString()}`, {}, 4000);
  if (!res.ok) throw new Error(`Chapters cache read failed (${res.status})`);
  return res.json();
}

export async function extractChapterUrl(
  url: string
): Promise<{ ok: boolean; title: string; images: string[]; cloudflare_blocked?: boolean }> {
  const res = await apiRequest(`/extract?url=${encodeURIComponent(url)}`, {}, 45000);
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

export async function fetchDiscoverSources(): Promise<{
  builtin: Array<{ id: string; label: string }>;
  custom: Array<{ id: string; host: string; origin: string; label: string }>;
}> {
  try {
    const res = await apiRequest('/api/discover/sources', {}, 3000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch {
    return { builtin: [], custom: [] };
  }
}

export async function checkSeriesUpdates(
  items: Array<{ series_id: string; series_name: string; url: string; local_max_ch: number }>
): Promise<Record<string, { online_latest_ch: number; local_max_ch: number; has_new: boolean }>> {
  if (!items.length) return {};
  try {
    const res = await apiRequest(
      '/api/series/check-updates',
      jsonInit('POST', { items }),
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
  chapterUrl?: string,
  options?: { refresh?: boolean }
): Promise<MangaChaptersResponse> {
  const params = new URLSearchParams({ series });
  if (chapterUrl) params.set('chapter_url', chapterUrl);
  if (options?.refresh) params.set('refresh', 'true');
  const res = await apiRequest(`/api/series/remote-chapters?${params.toString()}`, {}, 45000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Remote chapters failed (${res.status})`);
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
  const res = await apiRequest(`/api/catalog/browse?${qs.toString()}`, {}, 45000);
  if (!res.ok) throw new Error(`Catalog browse failed (${res.status})`);
  return res.json();
}

export async function fetchCatalogTags(): Promise<Record<string, CatalogTagEntry>> {
  try {
    const res = await apiRequest('/api/catalog/tags', {}, 4000);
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
  const res = await apiRequest(
    '/api/catalog/tags',
    jsonInit('PUT', { key, tag, title, url, ...meta })
  );
  if (!res.ok) throw new Error(`Tag save failed (${res.status})`);
  const d = await res.json();
  return d.tags || {};
}

export async function refreshCatalogTagsMetadata(): Promise<{
  tags: Record<string, CatalogTagEntry>;
  updated: number;
}> {
  const res = await apiRequest('/api/catalog/tags/refresh', { method: 'POST' });
  if (!res.ok) throw new Error(`Tag refresh failed (${res.status})`);
  const d = await res.json();
  return { tags: d.tags || {}, updated: Number(d.updated || 0) };
}

export async function fetchSitesHealth(): Promise<SitesHealthResponse> {
  const res = await apiRequest('/api/sites/health', { method: 'GET' }, 8000);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}

export async function triggerSitesHealthCheck(sites?: string[]): Promise<SitesHealthResponse> {
  const res = await apiRequest(
    '/api/sites/health/check',
    jsonInit('POST', sites && sites.length > 0 ? { sites } : {}),
    180000
  );
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  return res.json();
}
