import type {
  AutoCollectorChapterRef,
  AutoCollectorListResponse,
  AutoCollectorProcessRequest,
  AutoCollectorProcessResponse,
  AutoDatasetDriveStatusResponse,
  AutoDatasetOffloadResponse,
} from '../types/scanflow';
import {
  apiRequest,
  fetchWithTimeout,
  jsonInit,
  readJsonDetailError,
  resolveBackendUrl,
} from './http';

export async function fetchAutoCollectorArchives(): Promise<AutoCollectorListResponse> {
  const res = await apiRequest('/api/auto-collector/list', { method: 'GET' }, 10000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Auto-collector list failed (${res.status})`);
  }
  const data = (await res.json()) as AutoCollectorListResponse;
  return {
    ...data,
    items: (data.items || []).map((item) => ({
      ...item,
      download_url: resolveBackendUrl(item.download_url),
    })),
  };
}

export async function processAutoCollectorChapter(
  payload: AutoCollectorProcessRequest
): Promise<AutoCollectorProcessResponse> {
  const res = await apiRequest(
    '/api/auto-collector/process-chapter',
    jsonInit('POST', payload)
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `HTTP ${res.status}`);
  }
  const data = (await res.json()) as AutoCollectorProcessResponse;
  return {
    ...data,
    download_url: resolveBackendUrl(data.download_url),
  };
}

export async function deleteAutoCollectorArchive(
  series: string,
  filename: string
): Promise<{ ok: boolean }> {
  const res = await apiRequest(
    `/api/auto-collector/${encodeURIComponent(series)}/${encodeURIComponent(filename)}`,
    { method: 'DELETE' },
    10000
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Delete archive failed (${res.status})`);
  }
  return res.json();
}

export async function fetchDatasetDriveStatus(): Promise<AutoDatasetDriveStatusResponse> {
  const res = await apiRequest('/api/dataset/drive-status', { method: 'GET' }, 15000);
  if (!res.ok) {
    throw await readJsonDetailError(res, `Drive status failed (${res.status})`);
  }
  return res.json();
}

export async function offloadDatasetToDrive(opts: {
  dry_run?: boolean;
  include_v1?: boolean;
  delete_local?: boolean;
  delete_local_v1?: boolean;
  limit?: number;
}): Promise<AutoDatasetOffloadResponse> {
  const params = new URLSearchParams();
  if (opts.dry_run !== undefined) params.set('dry_run', String(opts.dry_run));
  if (opts.include_v1 !== undefined) params.set('include_v1', String(opts.include_v1));
  if (opts.delete_local !== undefined) params.set('delete_local', String(opts.delete_local));
  if (opts.delete_local_v1 !== undefined) params.set('delete_local_v1', String(opts.delete_local_v1));
  if (opts.limit !== undefined) params.set('limit', String(opts.limit));
  const res = await apiRequest(
    `/api/dataset/offload-to-drive?${params.toString()}`,
    { method: 'POST' },
    opts.dry_run === false ? 0 : 30000
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Drive offload failed (${res.status})`);
  }
  return res.json();
}

export interface AutoCollectorChaptersResult {
  chapters: AutoCollectorChapterRef[];
  title: string;
}

function fetchChaptersViaExtension(
  url: string,
  timeoutMs = 45000
): Promise<AutoCollectorChaptersResult> {
  return new Promise((resolve, reject) => {
    const requestId = `ext_ch_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
    let settled = false;
    const timer = setTimeout(() => {
      if (settled) return;
      settled = true;
      window.removeEventListener('message', onMsg);
      reject(new Error('Extension chapter fetch timed out'));
    }, timeoutMs);

    function onMsg(event: MessageEvent) {
      if (event.source !== window || !event.data || typeof event.data !== 'object') return;
      if (event.data.type !== 'SCANFLOW_EXT_CHAPTERS_RESULT' || event.data.requestId !== requestId) {
        return;
      }
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      window.removeEventListener('message', onMsg);
      if (event.data.ok && Array.isArray(event.data.chapters) && event.data.chapters.length > 0) {
        resolve({
          chapters: event.data.chapters as AutoCollectorChapterRef[],
          title: typeof event.data.title === 'string' ? event.data.title.trim() : '',
        });
      } else {
        reject(new Error(event.data.error || 'Extension found 0 chapters'));
      }
    }

    window.addEventListener('message', onMsg);
    window.postMessage(
      { type: 'SCANFLOW_EXT_FETCH_CHAPTERS', payload: { url, requestId } },
      '*'
    );
  });
}

export async function fetchChaptersForAutoCollector(
  url: string
): Promise<AutoCollectorChaptersResult> {
  const mdMatch = url.match(/mangadex\.org\/title\/([a-f0-9-]{36})/i);
  if (mdMatch) {
    let offset = 0;
    const allChs: Array<{
      id: string;
      attributes?: {
        chapter?: string | number;
        translatedLanguage?: string;
        pages?: number;
        externalUrl?: string | null;
      };
    }> = [];

    while (true) {
      const feedUrl =
        `https://api.mangadex.org/manga/${mdMatch[1]}/feed` +
        `?limit=100&offset=${offset}&order[chapter]=asc` +
        `&contentRating[]=safe&contentRating[]=suggestive&contentRating[]=erotica`;
      const resp = await fetchWithTimeout(feedUrl, { method: 'GET' }, 15000);
      if (!resp.ok) throw new Error(`MangaDex feed failed (${resp.status})`);
      const feedJson = await resp.json();
      const rawData = Array.isArray(feedJson?.data) ? feedJson.data : [];
      const batch = rawData.filter(
        (c: { attributes?: { externalUrl?: string | null; pages?: number } }) =>
          !c.attributes?.externalUrl && (c.attributes?.pages || 0) > 0
      );
      allChs.push(...batch);
      const total = Number(feedJson?.total || 0);
      offset += 100;
      if (offset >= total || rawData.length === 0) break;
    }

    return {
      chapters: allChs.map((c) => {
        const a = c.attributes || {};
        const ch = String(a.chapter ?? '?');
        return {
          chapter: ch,
          title: `Ch.${ch} [${(a.translatedLanguage || '?').toUpperCase()}] (${a.pages || 0}p)`,
          url: `https://mangadex.org/chapter/${c.id}`,
          mdId: c.id,
        };
      }),
      title: '',
    };
  }

  try {
    const res = await apiRequest(
      `/api/manga/chapters?url=${encodeURIComponent(url)}`,
      { method: 'GET' },
      45000
    );
    if (res.ok) {
      const data = await res.json();
      if (Array.isArray(data.chapters) && data.chapters.length > 0) {
        return {
          chapters: data.chapters.map((c: { chapter?: string | number; title?: string; url?: string }) => ({
            chapter: String(c.chapter ?? ''),
            title: String(c.title || `Ch.${c.chapter ?? '?'}`),
            url: c.url,
          })),
          title: typeof data.title === 'string' ? data.title.trim() : '',
        };
      }
    }
  } catch {
    // Fallback to extension below
  }

  return fetchChaptersViaExtension(url);
}

export interface AutoCollectorExtractResult {
  title: string;
  urls: string[];
  targetUrl: string;
  reason?: string;
  daily_limit?: boolean;
  app_exclusive?: boolean;
}

export async function extractAutoCollectorChapterImages(
  targetUrl: string,
  mdId?: string
): Promise<AutoCollectorExtractResult> {
  if (mdId) {
    const metaResp = await fetchWithTimeout(
      `https://api.mangadex.org/chapter/${encodeURIComponent(mdId)}`,
      { method: 'GET' },
      15000
    );
    if (!metaResp.ok) throw new Error(`MangaDex chapter meta failed (${metaResp.status})`);
    const metaJson = await metaResp.json();
    const attrs = metaJson?.data?.attributes || {};
    const title = `MangaDex — Ch. ${attrs.chapter || '?'}${attrs.title ? ` : ${attrs.title}` : ''}`;

    const serverResp = await fetchWithTimeout(
      `https://api.mangadex.org/at-home/server/${encodeURIComponent(mdId)}`,
      { method: 'GET' },
      15000
    );
    if (!serverResp.ok) throw new Error(`MangaDex server failed (${serverResp.status})`);
    const serverJson = await serverResp.json();
    const baseUrl = serverJson?.baseUrl;
    const hash = serverJson?.chapter?.hash;
    const dataFiles: string[] = serverJson?.chapter?.data || [];
    const dataSaverFiles: string[] = serverJson?.chapter?.dataSaver || [];
    const files = dataFiles.length > 0 ? dataFiles : dataSaverFiles;
    const folder = dataFiles.length > 0 ? 'data' : 'data-saver';
    if (!baseUrl || !hash || files.length === 0) {
      throw new Error('MangaDex chapter is external or empty.');
    }
    return {
      title,
      urls: files.map((file) => `${baseUrl}/${folder}/${hash}/${file}`),
      targetUrl: `https://mangadex.org/chapter/${mdId}`,
    };
  }

  const res = await apiRequest(
    `/extract?url=${encodeURIComponent(targetUrl)}`,
    { method: 'GET' },
    45000
  );
  if (res.status === 403 || res.status === 503) {
    throw new Error('Cloudflare detected');
  }
  if (!res.ok) {
    throw new Error(`Extract failed (${res.status})`);
  }
  const data = await res.json();
  if (data.cloudflare_blocked) {
    throw new Error('Cloudflare detected');
  }
  const rawList: Array<string | { url?: string }> =
    (Array.isArray(data.images) && data.images.length > 0 && data.images) ||
    (Array.isArray(data.dom_images) && data.dom_images.length > 0 && data.dom_images) ||
    (Array.isArray(data.intercepted_images) && data.intercepted_images) ||
    [];

  const seen = new Set<string>();
  const urls: string[] = [];
  for (const item of rawList) {
    const u = typeof item === 'string' ? item : item?.url || '';
    if (u && !seen.has(u)) {
      seen.add(u);
      urls.push(u);
    }
  }
  return {
    title: data.title || targetUrl,
    urls,
    targetUrl,
    reason: typeof data.reason === 'string' && data.reason ? data.reason : undefined,
    daily_limit: Boolean(data.daily_limit) || undefined,
    app_exclusive: Boolean(data.app_exclusive) || undefined,
  };
}
