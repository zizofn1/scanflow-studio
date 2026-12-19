import {
  ASSETS,
  buildDemoChapterListings,
  buildInitialDemoDetail,
  DEMO_SEARCH_CATALOG,
  INITIAL_DEMO_CAPTURES,
  INITIAL_DEMO_DATASET,
  INITIAL_DEMO_GLOSSARIES,
} from '../data/demoData';
import type {
  CaptureDetail,
  CapturePageData,
  CaptureSummary,
  CatalogTagEntry,
  CompletedStreamPage,
  DatasetStats,
  GlossaryData,
  GlossaryEntryValue,
  HealthStatus,
  MangaChaptersResponse,
  MangaSearchResponse,
  MangaSearchResult,
  PipelineJobEvent,
  PipelineRequest,
  SearchSource,
  SitesHealthResponse,
} from '../types/scanflow';
import { renderDemoWebtoonPage } from '../utils/demoTypesetter';
import { withCacheBuster } from '../utils/bubbleCanvas';

export const API_BASE =
  typeof window !== 'undefined' && window.location.port === '8000'
    ? ''
    : 'http://127.0.0.1:8000';

// Always use the real local Python bridge (no fake demo fallback)
let isDemoActive = false;
let demoCaptures: CaptureSummary[] = structuredClone(INITIAL_DEMO_CAPTURES);
const demoDetails = new Map<string, CaptureDetail>();
let demoGlossaries: Record<string, GlossaryData> = structuredClone(INITIAL_DEMO_GLOSSARIES);
let demoDataset: DatasetStats = structuredClone(INITIAL_DEMO_DATASET);

// Active simulated jobs for cancellation
const cancelledDemoJobs = new Set<string>();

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

export function isUsingDemoMode(): boolean {
  return isDemoActive;
}

export async function checkHealth(): Promise<HealthStatus> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/health`, { method: 'GET' }, 5000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    isDemoActive = false;
    return {
      online: true,
      bridgeOnline: data.status === 'ok',
      llamaOnline: Boolean(data.llama_online),
      llamaModel: String(data.llama_model || ''),
      llamaSlots: Number(data.llama_slots || 0),
      capturesCount: Number(data.captures_count || 0),
      demoMode: false,
      lastChecked: Date.now(),
    };
  } catch {
    return {
      online: false,
      bridgeOnline: false,
      llamaOnline: false,
      capturesCount: 0,
      demoMode: false,
      lastChecked: Date.now(),
    };
  }
}

export async function fetchCaptures(): Promise<CaptureSummary[]> {
  try {
    const res = await fetchWithTimeout(`${API_BASE}/api/captures`, {}, 8000);
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    return (data.chapters || []).map((c: CaptureSummary) => ({
      ...c,
      cover_url: resolveBackendUrl(c.cover_url),
    }));
  } catch {
    return [];
  }
}

async function ensureDemoDetailRendered(folder: string): Promise<CaptureDetail> {
  let detail = demoDetails.get(folder);
  if (!detail) {
    const summary = demoCaptures.find((c) => c.folder === folder) || demoCaptures[0];
    detail = buildInitialDemoDetail(summary);

    // Pre-composite realistic speech bubbles onto the artwork in Demo Mode
    const renderedImages = await Promise.all(
      detail.images.map(async (img, idx) => {
        const page = detail!.translated_pages[idx] || detail!.ocr_pages[idx];
        const bubbles = page?.bubbles || [];
        const orig = await renderDemoWebtoonPage(img.url, bubbles, 'original');
        let translatedUrl: string | undefined = undefined;
        if (summary.has_typeset) {
          const ar = await renderDemoWebtoonPage(img.url, bubbles, 'arabic');
          translatedUrl = ar.dataUrl;
        }
        return {
          ...img,
          // Keep raw artwork reference hidden via debug_url so re-typeset always draws cleanly from raw art
          debug_url: img.url,
          url: orig.dataUrl,
          translated_url: translatedUrl,
          width: orig.width,
          height: orig.height,
        };
      })
    );
    detail = { ...detail, images: renderedImages };
    demoDetails.set(folder, detail);
  }
  return structuredClone(detail);
}

export async function fetchCaptureDetail(folder: string): Promise<CaptureDetail> {
  if (!isDemoActive) {
    try {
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
    } catch {
      isDemoActive = true;
    }
  }
  return ensureDemoDetailRendered(folder);
}

export async function deleteCapture(folder: string): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/captures/${encodeURIComponent(folder)}`, { method: 'DELETE' });
    if (!res.ok) throw new Error(`Failed to delete ${folder}`);
    return { ok: true };
  }
  demoCaptures = demoCaptures.filter((c) => c.folder !== folder);
  demoDetails.delete(folder);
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
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/chapters/import`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    if (!res.ok) throw new Error(`Import failed (${res.status})`);
    const data = await res.json();
    return data;
  }

  const slug = `${payload.series || payload.title}_${payload.chapter || Date.now()}`
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .slice(0, 48);
  const folder = `${slug}_${Math.floor(Math.random() * 900 + 100)}`;
  const cover =
    payload.images[0]?.data_url ||
    payload.images[0]?.url ||
    (payload.lang === 'ch' ? ASSETS.coverCelestial : ASSETS.coverCrimson);

  const summary: CaptureSummary = {
    folder,
    title: payload.title || `${payload.series} Ch. ${payload.chapter}`,
    series: payload.series || payload.title,
    chapter: payload.chapter || '1',
    url: payload.url || '',
    lang: payload.lang || 'korean',
    image_count: Math.max(payload.images.length, 3),
    has_prepared: true,
    has_ocr: false,
    has_translation: false,
    has_typeset: false,
    in_dataset: false,
    cover_url: cover,
    updated_at: new Date().toISOString(),
  };
  demoCaptures = [summary, ...demoCaptures];

  // If user dropped real local images, wire them into detail
  const detail = buildInitialDemoDetail(summary);
  if (payload.images.some((i) => i.data_url)) {
    detail.images = payload.images.map((im, idx) => ({
      filename: `page_${String(idx + 1).padStart(3, '0')}.jpg`,
      url: im.data_url || im.url || ASSETS.pageRooftop,
      debug_url: im.data_url || im.url || ASSETS.pageRooftop,
    }));
  }
  demoDetails.set(folder, detail);

  return { ok: true, folder, capture: summary };
}

export async function saveBubbles(folder: string, pages: CapturePageData[]): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/captures/${encodeURIComponent(folder)}/bubbles`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pages }),
    });
    if (!res.ok) throw new Error(`Failed saving bubbles (${res.status})`);
    return { ok: true };
  }

  const existing = demoDetails.get(folder);
  if (existing) {
    existing.translated_pages = structuredClone(pages);
    existing.ocr_pages = structuredClone(pages);
    demoDetails.set(folder, existing);
  }
  return { ok: true };
}

export async function reTypesetSinglePage(
  folder: string,
  pageIdx: number
): Promise<{ ok: boolean; rendered: Array<{ page_idx: number; url: string; time_sec: number }> }> {
  if (!isDemoActive) {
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

  const t0 = performance.now();
  const detail = demoDetails.get(folder) || (await ensureDemoDetailRendered(folder));
  const img = detail.images[pageIdx];
  const page = detail.translated_pages[pageIdx] || detail.ocr_pages[pageIdx];
  if (!img || !page) {
    return { ok: false, rendered: [] };
  }

  const rawArt = img.debug_url || (pageIdx % 2 === 0 ? ASSETS.pageRooftop : ASSETS.pageDojo);
  const [origRendered, arRendered] = await Promise.all([
    renderDemoWebtoonPage(rawArt, page.bubbles, 'original'),
    renderDemoWebtoonPage(rawArt, page.bubbles, 'arabic'),
  ]);

  detail.images[pageIdx] = {
    ...img,
    url: origRendered.dataUrl,
    translated_url: arRendered.dataUrl,
  };
  demoDetails.set(folder, detail);

  // Mark capture summary as typeset
  demoCaptures = demoCaptures.map((c) =>
    c.folder === folder ? { ...c, has_ocr: true, has_translation: true, has_typeset: true } : c
  );

  const elapsed = Math.max(0.14, (performance.now() - t0) / 1000);
  return {
    ok: true,
    rendered: [{ page_idx: pageIdx, url: arRendered.dataUrl, time_sec: Number(elapsed.toFixed(2)) }],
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
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/jobs/pipeline`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(req),
    });
    if (!res.ok) throw new Error(`Pipeline start failed (${res.status})`);
    return res.json();
  }

  const jobId = `demo_job_${Date.now()}_${Math.floor(Math.random() * 1000)}`;
  return { ok: true, job_id: jobId };
}

export async function cancelPipelineJob(jobId: string): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/jobs/${encodeURIComponent(jobId)}/cancel`, { method: 'POST' });
    if (!res.ok) throw new Error(`Cancel failed (${res.status})`);
    return { ok: true };
  }
  cancelledDemoJobs.add(jobId);
  return { ok: true };
}

/**
 * Connects to live FastAPI SSE stream (`GET /api/jobs/{job_id}/stream`),
 * or simulates realistic page-by-page live streaming in Demo Mode.
 */
export function subscribeToPipelineJob(
  jobId: string,
  req: PipelineRequest,
  onEvent: (event: PipelineJobEvent) => void,
  onError?: (err: string) => void
): () => void {
  if (!isDemoActive && !jobId.startsWith('demo_job_')) {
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

  // Demo Mode live streaming simulation
  let aborted = false;
  const startedAt = Date.now();

  (async () => {
    const detail = await ensureDemoDetailRendered(req.folder);
    const totalPages = detail.images.length;
    const completedPages: CompletedStreamPage[] = [];

    const emit = (partial: Omit<PipelineJobEvent, 'job_id' | 'folder' | 'elapsed_sec' | 'completed_pages'>) => {
      if (aborted) return;
      onEvent({
        job_id: jobId,
        folder: req.folder,
        elapsed_sec: Number(((Date.now() - startedAt) / 1000).toFixed(1)),
        completed_pages: [...completedPages],
        ...partial,
      });
    };

    const wait = (ms: number) => new Promise((r) => setTimeout(r, ms));

    if (req.auto_stitch) {
      emit({
        status: 'running',
        stage: 'Smart Stitch',
        message: 'Assemblage intelligent et découpe des planches...',
        current: 1,
        total: totalPages,
        pct: 8,
        eta_sec: totalPages * 2,
      });
      await wait(480);
    }

    const demoArabicFallbacks = [
      'هذه الليلة، سينهار حاجز سيول بالكامل.',
      'قاتل فيلق الظل... لقد وجدتني أخيراً.',
      'كانغ جين-وو، نصل سيفك ينتهي هنا!',
      'بهذه الضربة الواحدة، سأُنهي كل شيء.',
      'لا تتهاون، المعركة لم تنتهِ بعد.',
      'ارفع طاقة السيف إلى أقصى حد!',
    ];

    for (let i = 0; i < totalPages; i++) {
      if (aborted || cancelledDemoJobs.has(jobId)) {
        emit({
          status: 'cancelled',
          stage: 'Annulé',
          message: 'Pipeline arrêté par l’utilisateur.',
          current: i,
          total: totalPages,
          pct: Math.round((i / totalPages) * 100),
          eta_sec: 0,
        });
        return;
      }

      const page = detail.translated_pages[i] || detail.ocr_pages[i];
      const bubbles = (page?.bubbles || []).map((b, bIdx) => ({
        ...b,
        translation:
          req.run_translate && !b.is_sfx
            ? b.translation || demoArabicFallbacks[(i * 2 + bIdx) % demoArabicFallbacks.length]
            : b.translation,
      }));

      // Step 1: OCR
      if (req.run_ocr) {
        emit({
          status: 'running',
          stage: 'OCR',
          message: `Page ${i + 1}/${totalPages} — Détection des bulles (${bubbles.length} bulles)`,
          current: i + 1,
          total: totalPages,
          pct: Math.min(96, Math.round(((i + 0.3) / totalPages) * 90 + 8)),
          eta_sec: Math.max(1, (totalPages - i) * 1.6),
        });
        await wait(340);
      }

      if (aborted || cancelledDemoJobs.has(jobId)) {
        emit({
          status: 'cancelled',
          stage: 'Annulé',
          message: 'Pipeline arrêté par l’utilisateur.',
          current: i,
          total: totalPages,
          pct: Math.round((i / totalPages) * 100),
          eta_sec: 0,
        });
        return;
      }

      // Step 2: Translate
      if (req.run_translate) {
        for (let b = 0; b < Math.min(bubbles.length, 3); b++) {
          emit({
            status: 'running',
            stage: 'Traduction',
            message: `Page ${i + 1}/${totalPages} — Bulle ${b + 1}/${bubbles.length} (LLM AR)`,
            current: i + 1,
            total: totalPages,
            pct: Math.min(97, Math.round(((i + 0.55 + b * 0.08) / totalPages) * 90 + 8)),
            eta_sec: Math.max(1, (totalPages - i) * 1.2),
          });
          await wait(220);
        }
      }

      // Update demo store bubbles
      if (detail.translated_pages[i]) {
        detail.translated_pages[i].bubbles = bubbles;
      }
      if (detail.ocr_pages[i]) {
        detail.ocr_pages[i].bubbles = bubbles;
      }

      // Step 3: Typeset & stream page live!
      let streamedUrl = detail.images[i].url;
      if (req.run_typeset) {
        emit({
          status: 'running',
          stage: 'Typeset',
          message: `Page ${i + 1}/${totalPages} — Rendu typographique Arabe RTL...`,
          current: i + 1,
          total: totalPages,
          pct: Math.min(98, Math.round(((i + 0.9) / totalPages) * 90 + 8)),
          eta_sec: Math.max(1, (totalPages - i - 1) * 1.2),
        });
        const rawArt = detail.images[i].debug_url || (i % 2 === 0 ? ASSETS.pageRooftop : ASSETS.pageDojo);
        const ar = await renderDemoWebtoonPage(rawArt, bubbles, 'arabic');
        detail.images[i].translated_url = ar.dataUrl;
        streamedUrl = ar.dataUrl;
        await wait(240);
      }

      completedPages.push({
        page_idx: i,
        file: detail.images[i].filename,
        url: streamedUrl,
        bubbles,
      });

      demoDetails.set(req.folder, detail);

      emit({
        status: 'running',
        stage: req.run_typeset ? 'Typeset' : req.run_translate ? 'Traduction' : 'OCR',
        message: `Page ${i + 1}/${totalPages} prête et affichée en direct`,
        current: i + 1,
        total: totalPages,
        pct: Math.min(99, Math.round(((i + 1) / totalPages) * 92 + 6)),
        eta_sec: Math.max(0, (totalPages - i - 1) * 1.1),
      });
    }

    demoCaptures = demoCaptures.map((c) =>
      c.folder === req.folder
        ? {
            ...c,
            has_prepared: c.has_prepared || req.auto_stitch,
            has_ocr: c.has_ocr || req.run_ocr,
            has_translation: c.has_translation || req.run_translate,
            has_typeset: c.has_typeset || req.run_typeset,
          }
        : c
    );

    emit({
      status: 'done',
      stage: 'Terminé',
      message: `${totalPages}/${totalPages} pages traitées avec succès.`,
      current: totalPages,
      total: totalPages,
      pct: 100,
      eta_sec: 0,
    });
  })();

  return () => {
    aborted = true;
    cancelledDemoJobs.add(jobId);
  };
}

export async function runBatchOcr(folders: string[]): Promise<{ ok: boolean; count: number }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/ocr/batch`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folders, lang: 'auto', auto_stitch: true }),
    });
    if (!res.ok) throw new Error(`Batch OCR failed (${res.status})`);
    return res.json();
  }
  await new Promise((r) => setTimeout(r, 600));
  demoCaptures = demoCaptures.map((c) =>
    folders.includes(c.folder) ? { ...c, has_prepared: true, has_ocr: true } : c
  );
  return { ok: true, count: folders.length };
}

export async function searchMangaOnline(
  query: string,
  source: SearchSource | string
): Promise<MangaSearchResponse> {
  if (!isDemoActive) {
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

  await new Promise((r) => setTimeout(r, 240));
  const q = query.trim().toLowerCase();
  const filtered = DEMO_SEARCH_CATALOG.filter((item) => {
    if (source !== 'all' && item.source !== source) return false;
    if (!q) return true;
    return (
      item.title.toLowerCase().includes(q) ||
      (item.description || '').toLowerCase().includes(q) ||
      item.source_label.toLowerCase().includes(q)
    );
  });
  return { ok: true, count: filtered.length, results: filtered };
}

export async function fetchMangaChapters(
  series: MangaSearchResult,
  options?: { refresh?: boolean; maxPages?: number }
): Promise<MangaChaptersResponse> {
  if (!isDemoActive) {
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
  await new Promise((r) => setTimeout(r, 200));
  return buildDemoChapterListings(series);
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
  if (!isDemoActive) {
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

  await new Promise((r) => setTimeout(r, 380));
  const blocked = url.toLowerCase().includes('cloudflare') || url.toLowerCase().includes('cf-test');
  if (blocked) {
    return { ok: false, title: '', images: [], cloudflare_blocked: true };
  }
  return {
    ok: true,
    title: url.split('/').filter(Boolean).pop() || 'Extracted Chapter',
    images: [ASSETS.pageRooftop, ASSETS.pageDojo, ASSETS.pageRooftop],
  };
}

// --- Glossaries ---
export async function fetchGlossarySeries(): Promise<string[]> {
  if (!isDemoActive) {
    const res = await fetchWithTimeout(`${API_BASE}/api/glossaries`, {}, 4000);
    if (!res.ok) throw new Error(`Failed loading glossaries (${res.status})`);
    const data = await res.json();
    return data.series || [];
  }
  return Object.keys(demoGlossaries);
}

export async function fetchGlossary(series: string): Promise<GlossaryData> {
  if (!isDemoActive) {
    const res = await fetchWithTimeout(`${API_BASE}/api/glossaries/${encodeURIComponent(series)}`, {}, 4000);
    if (!res.ok) return { series, entries: {} };
    return res.json();
  }
  return structuredClone(demoGlossaries[series] || { series, entries: {} });
}

export async function saveGlossary(
  series: string,
  entries: Record<string, GlossaryEntryValue>
): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/glossaries/${encodeURIComponent(series)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entries }),
    });
    if (!res.ok) throw new Error(`Failed saving glossary (${res.status})`);
    return { ok: true };
  }
  demoGlossaries[series] = { series, entries: structuredClone(entries) };
  return { ok: true };
}

// --- OCR Dataset ---
export async function fetchDatasetStats(): Promise<DatasetStats> {
  if (!isDemoActive) {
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
  return structuredClone(demoDataset);
}

export async function collectChapterToDataset(folder: string): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/dataset/collect`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ folder }),
    });
    if (!res.ok) throw new Error(`Collect failed (${res.status})`);
    return { ok: true };
  }
  demoCaptures = demoCaptures.map((c) => (c.folder === folder ? { ...c, in_dataset: true } : c));
  const cap = demoCaptures.find((c) => c.folder === folder);
  if (cap && !demoDataset.samples.some((s) => s.folder === folder)) {
    demoDataset.samples.unshift({
      id: `ds-${Date.now()}`,
      folder: cap.folder,
      series: cap.series,
      chapter: `Ch. ${cap.chapter}`,
      lang: cap.lang === 'ch' ? 'ZH' : cap.lang === 'en' ? 'EN' : 'KR',
      page_idx: 0,
      crop_url: ASSETS.pageRooftop,
      ocr_text: '새로운 챕터 OCR 샘플',
      ground_truth: '새로운 챕터 OCR 샘플',
      confidence: 0.91,
      verified: false,
      bubble_box: [90, 48, 360, 185],
    });
    demoDataset.total_crops = demoDataset.samples.length;
    demoDataset.total_chapters += 1;
  }
  return { ok: true };
}

export async function updateDatasetSample(id: string, groundTruth: string): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/dataset/samples/${encodeURIComponent(id)}`, {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ ground_truth: groundTruth, verified: true }),
    });
    if (!res.ok) throw new Error(`Sample update failed (${res.status})`);
    return { ok: true };
  }
  demoDataset.samples = demoDataset.samples.map((s) =>
    s.id === id ? { ...s, ground_truth: groundTruth, verified: true } : s
  );
  demoDataset.verified_count = demoDataset.samples.filter((s) => s.verified).length;
  return { ok: true };
}

export async function deleteDatasetSample(id: string): Promise<{ ok: boolean }> {
  if (!isDemoActive) {
    const res = await fetch(`${API_BASE}/api/dataset/samples/${encodeURIComponent(id)}`, {
      method: 'DELETE',
    });
    if (!res.ok) throw new Error(`Sample delete failed (${res.status})`);
    return { ok: true };
  }
  demoDataset.samples = demoDataset.samples.filter((s) => s.id !== id);
  demoDataset.total_crops = demoDataset.samples.length;
  demoDataset.verified_count = demoDataset.samples.filter((s) => s.verified).length;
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
): Promise<{ ok: boolean; series: string; added: number; count: number }> {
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
      lang: payload.lang || 'auto',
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
