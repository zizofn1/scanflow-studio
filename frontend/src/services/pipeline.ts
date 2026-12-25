import type { GlossaryMode, PipelineJobEvent, PipelineRequest } from '../types/scanflow';

export function readStoredGlossaryMode(): GlossaryMode {
  try {
    const sp = JSON.parse(localStorage.getItem('scanflow_studio_prefs') || '{}') as Record<string, unknown>;
    if (sp.glossaryMode === 'off' || sp.glossaryMode === 'after' || sp.glossaryMode === 'before') {
      return sp.glossaryMode;
    }
    return sp.autoGlossary ? 'before' : 'off';
  } catch {
    return 'off';
  }
}

export function writeStoredGlossaryMode(mode: GlossaryMode): void {
  try {
    const sp = JSON.parse(localStorage.getItem('scanflow_studio_prefs') || '{}') as Record<string, unknown>;
    localStorage.setItem(
      'scanflow_studio_prefs',
      JSON.stringify({ ...sp, glossaryMode: mode, autoGlossary: mode !== 'off' })
    );
  } catch {
    // ignore quota errors
  }
}
import { withCacheBuster } from '../utils/bubbleCanvas';
import { toPipelineLang } from '../utils/lang';
import {
  API_BASE,
  apiRequest,
  jsonInit,
  readJsonDetailError,
  resolveBackendUrl,
} from './http';

export async function reTypesetSinglePage(
  folder: string,
  pageIdx: number
): Promise<{ ok: boolean; rendered: Array<{ page_idx: number; url: string; time_sec: number }> }> {
  const res = await apiRequest(`/api/typeset/${encodeURIComponent(folder)}/page/${pageIdx}`, {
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
    const res = await apiRequest(`/api/jobs/active${qs}`, {}, 8000);
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.jobs) ? data.jobs : [];
  } catch {
    return [];
  }
}

export async function fetchAllJobs(signal?: AbortSignal): Promise<Array<Record<string, unknown>>> {
  try {
    const res = await apiRequest('/api/jobs/active?include_recent=true', { signal }, 8000);
    if (!res.ok) return [];
    const data = await res.json();
    return Array.isArray(data.jobs) ? data.jobs : [];
  } catch {
    return [];
  }
}

export async function startPipelineJob(req: PipelineRequest): Promise<{ ok: boolean; job_id: string }> {
  const res = await apiRequest('/api/jobs/pipeline', jsonInit('POST', req));
  if (!res.ok) throw new Error(`Pipeline start failed (${res.status})`);
  return res.json();
}

export async function startSeriesPipelineJob(payload: {
  folders: string[];
  series?: string;
  lang?: string;
  auto_stitch?: boolean;
  resume?: boolean;
  auto_glossary?: boolean;
  glossary_mode?: GlossaryMode;
}): Promise<{ ok: boolean; job_id: string; total_chapters: number }> {
  const mode: GlossaryMode =
    payload.glossary_mode ??
    (payload.auto_glossary === undefined
      ? readStoredGlossaryMode()
      : payload.auto_glossary
        ? 'before'
        : 'off');
  const res = await apiRequest(
    '/api/jobs/series-pipeline',
    jsonInit('POST', {
      folders: payload.folders,
      series: payload.series || null,
      lang: toPipelineLang(payload.lang, { allowAuto: true, fallback: 'auto' }),
      auto_stitch: payload.auto_stitch ?? true,
      resume: payload.resume ?? true,
      auto_glossary: mode !== 'off',
      glossary_mode: mode,
    })
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Series Auto All failed (${res.status})`);
  }
  return res.json();
}

export async function startSeriesGlossaryJob(req: {
  series: string;
  folders: string[];
  auto_merge?: boolean;
}): Promise<{
  ok: boolean;
  job_id: string;
  series: string;
  eligible_chapters: number;
  chapters_skipped: number;
}> {
  const res = await apiRequest(
    '/api/jobs/glossary-series',
    jsonInit('POST', {
      series: req.series,
      folders: req.folders,
      auto_merge: req.auto_merge ?? true,
    })
  );
  if (!res.ok) {
    throw await readJsonDetailError(res, `Series Auto-Glossary failed (${res.status})`);
  }
  return res.json();
}

export async function cancelPipelineJob(jobId: string): Promise<{ ok: boolean }> {
  const res = await apiRequest(`/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
  if (!res.ok) throw new Error(`Cancel failed (${res.status})`);
  return { ok: true };
}

export async function pausePipelineJob(jobId: string): Promise<{ ok: boolean; status?: string }> {
  const res = await apiRequest(`/api/jobs/${encodeURIComponent(jobId)}/pause`, { method: 'POST' });
  if (!res.ok) throw new Error(`Pause failed (${res.status})`);
  return res.json();
}

export async function resumePipelineJob(
  jobId: string
): Promise<{ ok: boolean; status?: string; new_job_id?: string }> {
  const res = await apiRequest(`/api/jobs/${encodeURIComponent(jobId)}/resume`, { method: 'POST' });
  if (!res.ok) throw new Error(`Resume failed (${res.status})`);
  return res.json();
}

export async function clearDoneJobs(): Promise<{ ok: boolean }> {
  const res = await apiRequest('/api/jobs/clear-done', { method: 'POST' });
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
    const res = await apiRequest('/api/jobs/download-track', jsonInit('POST', payload));
    if (!res.ok) return { ok: false, job_id: payload.job_id || '' };
    return res.json();
  } catch {
    return { ok: false, job_id: payload.job_id || '' };
  }
}

/**
 * Connects to live FastAPI SSE stream (`GET /api/jobs/{job_id}/stream`)
 * with bounded exponential reconnect backoff.
 */
export function subscribeToPipelineJob(
  jobId: string,
  _req: PipelineRequest,
  onEvent: (event: PipelineJobEvent) => void,
  onError?: (err: string) => void
): () => void {
  const MAX_RETRIES = 4;
  const BASE_DELAY_MS = 500;
  const stampedUrls = new Map<number, string>();
  let closed = false;
  let retryCount = 0;
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
  let es: EventSource | null = null;

  const closeStream = () => {
    closed = true;
    if (reconnectTimer !== null) {
      clearTimeout(reconnectTimer);
      reconnectTimer = null;
    }
    if (es) {
      es.close();
      es = null;
    }
  };

  const connect = () => {
    if (closed) return;
    const current = new EventSource(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/stream`);
    es = current;

    current.onmessage = (msg) => {
      if (closed) return;
      retryCount = 0;
      try {
        const parsed: PipelineJobEvent = JSON.parse(msg.data);
        const stamp = Date.now();
        const normalized: PipelineJobEvent = {
          ...parsed,
          completed_pages: (parsed.completed_pages || []).map((p) => {
            const cached = stampedUrls.get(p.page_idx);
            if (cached) {
              return { ...p, url: cached };
            }
            const url = withCacheBuster(resolveBackendUrl(p.url), stamp);
            stampedUrls.set(p.page_idx, url);
            return { ...p, url };
          }),
        };
        onEvent(normalized);
        const st = normalized.status as string;
        if (st === 'done' || st === 'error' || st === 'cancelled' || st === 'interrupted') {
          closeStream();
        }
      } catch {
        // Ignore malformed SSE heartbeats
      }
    };

    current.onerror = () => {
      if (closed) return;
      current.close();
      if (es === current) {
        es = null;
      }
      if (retryCount < MAX_RETRIES) {
        const delay = BASE_DELAY_MS * Math.pow(2, retryCount);
        retryCount += 1;
        reconnectTimer = setTimeout(() => {
          reconnectTimer = null;
          connect();
        }, delay);
        return;
      }
      closeStream();
      onError?.('Connexion SSE interrompue avec le pont local.');
    };
  };

  connect();
  return closeStream;
}

export async function runBatchOcr(folders: string[]): Promise<{ ok: boolean; count: number }> {
  const res = await apiRequest(
    '/api/ocr/batch',
    jsonInit('POST', { folders, lang: 'auto', auto_stitch: true })
  );
  if (!res.ok) throw new Error(`Batch OCR failed (${res.status})`);
  return res.json();
}
