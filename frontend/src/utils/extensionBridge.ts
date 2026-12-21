import type {
  CaptureSummary,
  ImagesIntegrity,
  MangaChapterListing,
  MangaChaptersResponse,
} from '../types/scanflow';
import {
  extractChapterUrl,
  fetchCachedMangaChapters,
  fetchRemoteSeriesChapters,
  importChapterToWorkspace,
  reimportChapterImages,
  saveCachedMangaChapters,
} from '../services/api';

const GENERIC_SITE_SYNOPSIS_RE =
  /(?:comix\s+is\s+the\s+best\s+site\s+to\s+read|best\s+(?:site|website)\s+to\s+read\s+(?:manga|manhwa|manhua|webtoon|comics?)|read\s+(?:free\s+)?(?:manga|manhwa|manhua|webtoon)s?\s+online\s+(?:for\s+)?free|أفضل\s+موقع\s+لقراءة\s+(?:ال)?(?:مانغا|مانجا|مانهوا|مانها|ويبتون)|(?:كوميكس|comix)\s+هو\s+أفضل\s+موقع|لقراءة\s+(?:ال)?(?:مانغا|مانجا|مانهوا)\s+(?:أون\s*لاين|اون\s*لاين|مجان[اًا]))/i;

export function isGenericSiteSynopsis(text?: string | null): boolean {
  const clean = (text || '').trim();
  if (!clean) return true;
  return GENERIC_SITE_SYNOPSIS_RE.test(clean);
}

export function sanitizeSynopsis(text?: string | null): string {
  const clean = (text || '').trim();
  if (!clean || isGenericSiteSynopsis(clean)) return '';
  return clean;
}

/**
 * Mirrors backend `sites.utils.derive_series_url_from_chapter` so the frontend
 * hits the exact same 6h chapter cache key populated by `SeriesChaptersModal`.
 */
export function deriveCanonicalSeriesUrl(rawUrl: string): string {
  const trimmed = (rawUrl || '').trim();
  if (!trimmed || !/^https?:\/\//i.test(trimmed)) return '';
  try {
    const u = new URL(trimmed);
    const host = u.hostname.toLowerCase();
    const origin = `${u.protocol}//${u.host}`;
    if (host.includes('webtoons.com')) {
      const titleNo = u.searchParams.get('title_no');
      if (titleNo) {
        const parts = u.pathname.split('/').filter(Boolean);
        if (parts.length >= 3) {
          return `https://www.webtoons.com/${parts[0]}/${parts[1]}/${parts[2]}/list?title_no=${encodeURIComponent(titleNo)}`;
        }
      }
    }
    if (host.includes('comic.naver.com')) {
      const titleId = u.searchParams.get('titleId');
      if (titleId) {
        return `https://comic.naver.com/webtoon/list?titleId=${encodeURIComponent(titleId)}`;
      }
    }
    const mTitle = u.pathname.match(/^\/title\/([^/]+)(?:\/.*)?$/i);
    if (mTitle) {
      return `${origin}/title/${mTitle[1]}`;
    }
    const mSeries = u.pathname.match(/^\/series\/([^/]+)(?:\/.*)?$/i);
    if (mSeries) {
      return `${origin}/series/${mSeries[1]}`;
    }
    const mCh = u.pathname.match(/^\/([a-z0-9-]+?)-(?:chapter|ch|ep)-\d+\/?$/i);
    if (mCh) {
      return `${origin}/manga/${mCh[1]}/`;
    }
    const mMadara = u.pathname.match(/^\/manga\/([^/]+)(?:\/.*)?$/i);
    if (mMadara) {
      return `${origin}/manga/${mMadara[1]}/`;
    }
    return `${origin}${u.pathname.replace(/\/+$/, '') || '/'}${u.search}`;
  } catch {
    return trimmed;
  }
}

export const KNOWN_CF_HOSTS = ['comix.li', 'asurascans.com', 'arabshentai.com'] as const;

export function isKnownCloudflareUrl(url: string): boolean {
  if (!url) return false;
  try {
    const host = new URL(url).hostname.toLowerCase();
    return KNOWN_CF_HOSTS.some((cfHost) => host === cfHost || host.endsWith(`.${cfHost}`));
  } catch {
    const lower = url.toLowerCase();
    return KNOWN_CF_HOSTS.some((cfHost) => lower.includes(cfHost));
  }
}

export function isWebtoonSnapInstalled(): boolean {
  if (typeof document === 'undefined') return false;
  return Boolean(document.documentElement?.dataset?.webtoonsnapInstalled);
}

export interface ExtExtractProgress {
  progress: number;
  statusText: string;
  captchaDetected?: boolean;
  totalSaved?: number;
}

export interface ExtExtractResult {
  ok: boolean;
  folder: string | null;
  totalSaved: number;
  images?: string[];
  referer?: string;
  error?: string;
  captchaDetected?: boolean;
}

export interface ExtExtractParams {
  url: string;
  title?: string;
  series?: string;
  chapter?: string;
  coverUrl?: string;
  lang: string;
  strategy?: 'auto' | 'direct' | 'screenshot';
  outputMode?: 'original' | 'clean' | 'ocr';
  urlsOnly?: boolean;
  autoSendLocal?: boolean;
  timeoutMs?: number;
  onProgress?: (status: ExtExtractProgress) => void;
}

interface ExtStatusMessageData {
  type?: string;
  requestId?: string;
  status?: {
    running?: boolean;
    requestId?: string;
    urlsOnly?: boolean;
    images?: string[];
    referer?: string;
    progress?: number;
    statusText?: string;
    folder?: string | null;
    lastFolder?: string | null;
    totalSaved?: number;
    error?: string | null;
    captchaDetected?: boolean;
  };
}

/**
 * Triggers WebtoonSnap extension chapter extraction via window.postMessage
 * (`SCANFLOW_EXT_EXTRACT` -> polled `SCANFLOW_EXT_STATUS`) and resolves once
 * the extension reports `running: false`.
 */
export function extractChapterViaExtension(params: ExtExtractParams): Promise<ExtExtractResult> {
  if (typeof window === 'undefined') {
    return Promise.resolve({
      ok: false,
      folder: null,
      totalSaved: 0,
      error: 'WebtoonSnap unavailable outside browser.',
    });
  }

  const requestId = `ext_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const timeoutMs = params.timeoutMs ?? 120000;

  return new Promise<ExtExtractResult>((resolve) => {
    let settled = false;
    let sawRunning = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const cleanup = () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      window.removeEventListener('message', onMessage);
    };

    const finish = (result: ExtExtractResult) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(result);
    };

    const onMessage = (event: MessageEvent) => {
      if (event.source !== window || !event.data || typeof event.data !== 'object') return;
      const data = event.data as ExtStatusMessageData;
      if (data.type !== 'SCANFLOW_EXT_STATUS') return;
      const st = data.status;
      if (!st || typeof st !== 'object') return;

      const msgReqId = data.requestId || st.requestId || '';
      if (msgReqId && msgReqId !== requestId) return;

      const totalSaved = Number(st.totalSaved ?? 0);
      const statusText = String(st.statusText || '');
      const progress = Number(st.progress ?? 0);
      const captchaDetected = Boolean(
        st.captchaDetected || /cloudflare|captcha/i.test(statusText)
      );

      if (st.running) {
        sawRunning = true;
        params.onProgress?.({
          progress,
          statusText: statusText || 'Extraction via WebtoonSnap...',
          captchaDetected,
          totalSaved,
        });
        return;
      }

      // Finished (`running: false`)
      if (params.urlsOnly) {
        const images = Array.isArray(st.images)
          ? st.images.filter((u): u is string => typeof u === 'string' && u.length > 0)
          : [];
        const referer = typeof st.referer === 'string' && st.referer ? st.referer : params.url;
        if (!st.error && images.length > 0) {
          finish({
            ok: true,
            folder: null,
            totalSaved: images.length,
            images,
            referer,
            captchaDetected,
          });
          return;
        }
        finish({
          ok: false,
          folder: null,
          totalSaved: 0,
          images: [],
          referer,
          error: st.error ? String(st.error) : 'Aucune URL extraite par WebtoonSnap.',
          captchaDetected,
        });
        return;
      }

      if (st.error) {
        finish({
          ok: false,
          folder: st.folder || st.lastFolder || null,
          totalSaved,
          error: String(st.error),
          captchaDetected,
        });
        return;
      }

      const folder = st.folder || st.lastFolder || null;
      if (!folder && totalSaved === 0 && !sawRunning) {
        finish({
          ok: false,
          folder: null,
          totalSaved: 0,
          error: 'WebtoonSnap did not save any images.',
          captchaDetected,
        });
        return;
      }

      if (folder && totalSaved > 0) {
        finish({
          ok: true,
          folder,
          totalSaved,
          captchaDetected,
        });
        return;
      }

      finish({
        ok: false,
        folder,
        totalSaved,
        error: 'Aucune image extraite par WebtoonSnap.',
        captchaDetected,
      });
    };

    window.addEventListener('message', onMessage);
    timer = setTimeout(() => {
      finish({
        ok: false,
        folder: null,
        totalSaved: 0,
        error: 'Délai dépassé lors de la capture WebtoonSnap.',
      });
    }, timeoutMs);

    params.onProgress?.({
      progress: 5,
      statusText: params.urlsOnly ? 'Extraction des URLs via WebtoonSnap…' : 'Ouverture via WebtoonSnap...',
      captchaDetected: false,
      totalSaved: 0,
    });

    window.postMessage(
      {
        type: 'SCANFLOW_EXT_EXTRACT',
        payload: {
          url: params.url,
          requestId,
          title: params.title,
          series: params.series,
          chapter: params.chapter,
          coverUrl: params.coverUrl || '',
          cover_url: params.coverUrl || '',
          lang: params.lang,
          strategy: params.strategy || 'auto',
          outputMode: params.outputMode || 'original',
          urlsOnly: Boolean(params.urlsOnly),
          autoSendLocal: params.urlsOnly ? false : (params.autoSendLocal ?? true),
        },
      },
      '*'
    );
  });
}

export interface ExtractAndImportParams {
  url: string;
  title: string;
  series: string;
  chapter: string;
  lang: string;
  category?: string;
  coverUrl?: string;
  extensionInstalled: boolean;
  onProgress?: (status: ExtExtractProgress & { via: 'backend' | 'extension' }) => void;
}

export type ExtractAndImportResult =
  | {
      ok: true;
      folder: string;
      capture: CaptureSummary;
      imageCount: number;
      requestedCount?: number;
      failedCount?: number;
      imagesIntegrity?: ImagesIntegrity;
      via: 'backend' | 'extension';
    }
  | {
      ok: false;
      blocked: boolean;
      error: string;
      via?: 'backend' | 'extension';
    };

function buildExtensionCaptureSummary(
  folder: string,
  params: ExtractAndImportParams,
  imageCount: number
): CaptureSummary {
  return {
    folder,
    title: params.title,
    series: params.series,
    chapter: params.chapter,
    category: params.category || '',
    url: params.url,
    lang: params.lang,
    image_count: imageCount,
    has_prepared: false,
    has_ocr: false,
    has_translation: false,
    has_typeset: false,
    in_dataset: false,
    cover_url: params.coverUrl || '',
  };
}

function isCdnBlockedError(err: unknown): boolean {
  if (!err || typeof err !== 'object') return false;
  const e = err as { code?: string; status?: number; message?: string };
  if (e.code === 'cdn_blocked' || e.status === 502 || e.status === 403) return true;
  const msg = String(e.message || '');
  return /cdn_blocked|403|cloudflare|failed to download|import failed \((502|403)\)/i.test(msg);
}

/**
 * Extracts and imports a chapter using the 3-step Hybrid Download Mode:
 * 1. Backend fast path: `/extract` -> `POST /api/chapters/import` (zero extension tab).
 * 2. Hybrid mode: on `cloudflare_blocked` or 0 images, WebtoonSnap extracts URLs ONLY
 *    (`urlsOnly: true`) and Python downloads all images in parallel.
 * 3. Automatic blob fallback: only if the image CDN blocks Python (`502`/`403`/`cdn_blocked`).
 */
export async function extractAndImportChapter(
  params: ExtractAndImportParams
): Promise<ExtractAndImportResult> {
  const canUseExt = params.extensionInstalled || isWebtoonSnapInstalled();

  const importImagesViaPython = async (
    imageUrls: string[],
    referer: string
  ): Promise<ExtractAndImportResult> => {
    const imported = await importChapterToWorkspace({
      title: params.title,
      url: params.url,
      lang: params.lang,
      series: params.series,
      chapter: params.chapter,
      category: params.category || undefined,
      cover_url: params.coverUrl || undefined,
      referer,
      images: imageUrls.map((u) => ({ url: u })),
    });

    const capture: CaptureSummary = imported.capture ?? {
      folder: imported.folder,
      title: params.title,
      series: params.series,
      chapter: params.chapter,
      url: params.url,
      lang: params.lang,
      image_count: imageUrls.length,
      has_prepared: false,
      has_ocr: false,
      has_translation: false,
      has_typeset: false,
      in_dataset: false,
      cover_url: params.coverUrl || '',
    };

    return {
      ok: true,
      folder: imported.folder,
      capture,
      imageCount: imported.saved_count ?? imageUrls.length,
      requestedCount: imported.requested_count ?? imageUrls.length,
      failedCount: imported.failed_count ?? 0,
      imagesIntegrity: imported.images_integrity,
      via: 'backend',
    };
  };

  const runFullBlobFallback = async (statusMsg?: string): Promise<ExtractAndImportResult> => {
    params.onProgress?.({
      progress: 65,
      statusText: statusMsg || 'CDN bloqué — capture complète via WebtoonSnap…',
      via: 'extension',
    });
    const extRes = await extractChapterViaExtension({
      url: params.url,
      title: params.title,
      series: params.series,
      chapter: params.chapter,
      coverUrl: params.coverUrl,
      lang: params.lang,
      urlsOnly: false,
      autoSendLocal: true,
      onProgress: (st) => params.onProgress?.({ ...st, via: 'extension' }),
    });
    if (extRes.ok && extRes.folder) {
      return {
        ok: true,
        folder: extRes.folder,
        capture: buildExtensionCaptureSummary(extRes.folder, params, extRes.totalSaved),
        imageCount: extRes.totalSaved,
        via: 'extension',
      };
    }
    return {
      ok: false,
      blocked: Boolean(extRes.captchaDetected),
      error: extRes.error || 'Échec de la capture via WebtoonSnap.',
      via: 'extension',
    };
  };

  // Step 1 — Try backend first (fast path, never blindly skip KNOWN_CF_HOSTS)
  params.onProgress?.({
    progress: 15,
    statusText: `Extraction de ${params.title}…`,
    via: 'backend',
  });

  const ext = await extractChapterUrl(params.url);
  if (!ext.cloudflare_blocked && ext.images.length > 0) {
    params.onProgress?.({
      progress: 45,
      statusText: 'Téléchargement rapide via serveur Python…',
      via: 'backend',
    });
    try {
      return await importImagesViaPython(ext.images, params.url);
    } catch (err) {
      if (canUseExt && isCdnBlockedError(err)) {
        return runFullBlobFallback();
      }
      throw err;
    }
  }

  // Step 2 — Hybrid Mode: WebtoonSnap extracts URLs ONLY -> Python downloads in parallel
  if (!canUseExt) {
    return {
      ok: false,
      blocked: true,
      error: 'Cloudflare ou 0 images trouvées — utilise WebtoonSnap.',
      via: 'backend',
    };
  }

  params.onProgress?.({
    progress: 20,
    statusText: 'Extraction des URLs via WebtoonSnap…',
    via: 'extension',
  });

  const urlsRes = await extractChapterViaExtension({
    url: params.url,
    title: params.title,
    series: params.series,
    chapter: params.chapter,
    coverUrl: params.coverUrl,
    lang: params.lang,
    urlsOnly: true,
    autoSendLocal: false,
    onProgress: (st) => params.onProgress?.({ ...st, via: 'extension' }),
  });

  if (urlsRes.ok && urlsRes.images && urlsRes.images.length > 0) {
    params.onProgress?.({
      progress: 55,
      statusText: 'Téléchargement rapide via serveur Python…',
      via: 'backend',
    });
    try {
      return await importImagesViaPython(urlsRes.images, urlsRes.referer || params.url);
    } catch (err) {
      if (isCdnBlockedError(err)) {
        return runFullBlobFallback();
      }
      throw err;
    }
  }

  if (!urlsRes.ok && urlsRes.captchaDetected) {
    return {
      ok: false,
      blocked: true,
      error: urlsRes.error || 'Échec de la capture via WebtoonSnap.',
      via: 'extension',
    };
  }

  // Step 3 — Automatic blob fallback (e.g., canvas/DRM reader or 0 extracted URLs)
  return runFullBlobFallback();
}

export interface ReimportChapterImagesParams {
  folder: string;
  chapterUrl: string;
  title?: string;
  series?: string;
  chapter?: string;
  lang: string;
  coverUrl?: string;
  extensionInstalled: boolean;
  onProgress?: (status: ExtExtractProgress & { via: 'backend' | 'extension' }) => void;
}

export type ReimportChapterImagesResult =
  | {
      ok: true;
      folder: string;
      requestedCount: number;
      savedCount: number;
      failedCount: number;
      imagesIntegrity: ImagesIntegrity;
      hasPrevTranslations: boolean;
      via: 'backend' | 'extension';
    }
  | {
      ok: false;
      blocked: boolean;
      error: string;
      via?: 'backend' | 'extension';
    };

/**
 * Re-downloads all images for an existing chapter in-place using the Hybrid Mode:
 * 1. Backend fast path: `extractChapterUrl` -> `POST /api/captures/{folder}/reimport-images`.
 * 2. Extension URL extraction fallback (`urlsOnly: true`) -> `POST /api/captures/{folder}/reimport-images`.
 */
export async function reimportChapterImagesWithFallback(
  params: ReimportChapterImagesParams
): Promise<ReimportChapterImagesResult> {
  const canUseExt = params.extensionInstalled || isWebtoonSnapInstalled();

  const submitToBackend = async (
    images: string[],
    referer: string,
    via: 'backend' | 'extension'
  ): Promise<ReimportChapterImagesResult> => {
    const res = await reimportChapterImages(params.folder, {
      images,
      referer,
      chapter_url: params.chapterUrl,
      cover_url: params.coverUrl || undefined,
    });
    return {
      ok: true,
      folder: res.folder,
      requestedCount: res.requested_count,
      savedCount: res.saved_count,
      failedCount: res.failed_count,
      imagesIntegrity: res.images_integrity,
      hasPrevTranslations: res.has_prev_translations,
      via,
    };
  };

  params.onProgress?.({
    progress: 15,
    statusText: 'Extraction des URLs du chapitre…',
    via: 'backend',
  });

  const ext = await extractChapterUrl(params.chapterUrl);
  if (!ext.cloudflare_blocked && ext.images.length > 0) {
    params.onProgress?.({
      progress: 45,
      statusText: 'Re-téléchargement des images en cours…',
      via: 'backend',
    });
    try {
      return await submitToBackend(ext.images, params.chapterUrl, 'backend');
    } catch (err) {
      if (!canUseExt || !isCdnBlockedError(err)) {
        return {
          ok: false,
          blocked: isCdnBlockedError(err),
          error: err instanceof Error ? err.message : 'Échec du re-téléchargement.',
          via: 'backend',
        };
      }
    }
  }

  if (!canUseExt) {
    return {
      ok: false,
      blocked: true,
      error: 'Cloudflare ou 0 images trouvées — installe/ouvre WebtoonSnap pour réparer ce chapitre.',
      via: 'backend',
    };
  }

  params.onProgress?.({
    progress: 30,
    statusText: 'Extraction des URLs via WebtoonSnap…',
    via: 'extension',
  });

  const urlsRes = await extractChapterViaExtension({
    url: params.chapterUrl,
    title: params.title,
    series: params.series,
    chapter: params.chapter,
    coverUrl: params.coverUrl,
    lang: params.lang,
    urlsOnly: true,
    autoSendLocal: false,
    onProgress: (st) => params.onProgress?.({ ...st, via: 'extension' }),
  });

  if (urlsRes.ok && urlsRes.images && urlsRes.images.length > 0) {
    params.onProgress?.({
      progress: 65,
      statusText: 'Re-téléchargement des images via serveur Python…',
      via: 'backend',
    });
    try {
      return await submitToBackend(urlsRes.images, urlsRes.referer || params.chapterUrl, 'extension');
    } catch (err) {
      return {
        ok: false,
        blocked: isCdnBlockedError(err),
        error: err instanceof Error ? err.message : 'Échec du re-téléchargement.',
        via: 'extension',
      };
    }
  }

  return {
    ok: false,
    blocked: Boolean(urlsRes.captchaDetected),
    error: urlsRes.error || 'Aucune URL extraite par WebtoonSnap.',
    via: 'extension',
  };
}

export interface ExtChaptersPhase {
  phase: 'idle' | 'background' | 'captcha' | 'paginating';
  message: string;
  captchaDetected?: boolean;
  pagesScanned?: number;
}

export interface ExtFetchChaptersParams {
  url: string;
  refresh?: boolean;
  timeoutMs?: number;
  signal?: AbortSignal;
  onStatus?: (status: ExtChaptersPhase) => void;
}

export interface ExtFetchChaptersResult {
  ok: boolean;
  title: string;
  chapters: MangaChapterListing[];
  cached: boolean;
  captchaDetected: boolean;
  pagesScanned: number;
  error?: string;
  cancelled?: boolean;
  timedOut?: boolean;
}

/**
 * Triggers WebtoonSnap extension chapter listing (`SCANFLOW_EXT_FETCH_CHAPTERS`
 * -> `SCANFLOW_EXT_CHAPTERS_STATUS` / `SCANFLOW_EXT_CHAPTERS_RESULT`) with
 * cancellation (`SCANFLOW_EXT_CANCEL_FETCH_CHAPTERS`) and a 95s default timeout.
 */
export function fetchChaptersViaExtension(
  seriesUrl: string,
  options: Omit<ExtFetchChaptersParams, 'url'> = {}
): Promise<ExtFetchChaptersResult> {
  if (typeof window === 'undefined') {
    return Promise.resolve({
      ok: false,
      title: '',
      chapters: [],
      cached: false,
      captchaDetected: false,
      pagesScanned: 0,
      error: 'WebtoonSnap unavailable outside browser.',
    });
  }

  if (options.signal?.aborted) {
    return Promise.resolve({
      ok: false,
      title: '',
      chapters: [],
      cached: false,
      captchaDetected: false,
      pagesScanned: 0,
      cancelled: true,
    });
  }

  const requestId = `ch_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
  const timeoutMs = options.timeoutMs ?? 95000;

  return new Promise<ExtFetchChaptersResult>((resolve) => {
    let settled = false;
    let timer: ReturnType<typeof setTimeout> | null = null;

    const sendCancel = () => {
      try {
        window.postMessage(
          { type: 'SCANFLOW_EXT_CANCEL_FETCH_CHAPTERS', payload: { requestId } },
          '*'
        );
      } catch {
        // ignore
      }
    };

    const onAbort = () => {
      sendCancel();
      finish({
        ok: false,
        title: '',
        chapters: [],
        cached: false,
        captchaDetected: false,
        pagesScanned: 0,
        cancelled: true,
      });
    };

    const cleanup = () => {
      if (timer) {
        clearTimeout(timer);
        timer = null;
      }
      window.removeEventListener('message', onMessage);
      options.signal?.removeEventListener('abort', onAbort);
    };

    const finish = (res: ExtFetchChaptersResult) => {
      if (settled) return;
      settled = true;
      cleanup();
      resolve(res);
    };

    const onMessage = (event: MessageEvent) => {
      const d = event.data;
      if (!d || typeof d !== 'object') return;
      if (d.requestId && d.requestId !== requestId) return;

      if (d.type === 'SCANFLOW_EXT_CHAPTERS_STATUS') {
        options.onStatus?.({
          phase: (d.phase as ExtChaptersPhase['phase']) || 'background',
          message: String(d.message || ''),
          captchaDetected: Boolean(d.captchaDetected),
          pagesScanned: Number(d.pagesScanned) || undefined,
        });
        return;
      }

      if (d.type !== 'SCANFLOW_EXT_CHAPTERS_RESULT') return;

      const chapters = Array.isArray(d.chapters) ? (d.chapters as MangaChapterListing[]) : [];
      finish({
        ok: Boolean(d.ok) && chapters.length > 0,
        title: String(d.title || ''),
        chapters,
        cached: Boolean(d.cached),
        captchaDetected: Boolean(d.captchaDetected || d.cloudflare_blocked),
        pagesScanned: Number(d.pagesScanned) || 1,
        error: d.error ? String(d.error) : undefined,
      });
    };

    window.addEventListener('message', onMessage);
    options.signal?.addEventListener('abort', onAbort, { once: true });

    timer = setTimeout(() => {
      sendCancel();
      finish({
        ok: false,
        title: '',
        chapters: [],
        cached: false,
        captchaDetected: true,
        pagesScanned: 0,
        timedOut: true,
        error: 'Délai dépassé lors de la récupération via WebtoonSnap.',
      });
    }, timeoutMs);

    options.onStatus?.({
      phase: 'background',
      message: 'Récupération des chapitres via WebtoonSnap (arrière-plan)...',
      captchaDetected: false,
    });

    window.postMessage(
      {
        type: 'SCANFLOW_EXT_FETCH_CHAPTERS',
        payload: {
          url: seriesUrl,
          requestId,
          refresh: Boolean(options.refresh),
        },
      },
      '*'
    );
  });
}

export interface FetchRemoteChaptersWithFallbackParams {
  seriesName: string;
  rawUrl: string;
  refresh?: boolean;
  extensionInstalled?: boolean;
  signal?: AbortSignal;
  onStatus?: (status: ExtChaptersPhase) => void;
  timeoutMs?: number;
}

/**
 * Fetches remote chapters for `Library -> SeriesDetail -> Site Original`:
 * 1. Canonicalizes chapter URLs to their series URL so the 6h cache matches `SeriesChaptersModal`.
 * 2. Checks the 6h backend cache (unless `refresh=true`).
 * 3. Fast-paths known Cloudflare hosts to WebtoonSnap if installed.
 * 4. Calls backend `fetchRemoteSeriesChapters(...)`; falls back to WebtoonSnap on CF, 0 chapters, or timeout/error.
 */
export async function fetchRemoteChaptersWithFallback(
  params: FetchRemoteChaptersWithFallbackParams
): Promise<MangaChaptersResponse> {
  const canonicalUrl = deriveCanonicalSeriesUrl(params.rawUrl) || (params.rawUrl || '').trim();
  const canUseExt = Boolean(params.extensionInstalled || isWebtoonSnapInstalled());

  const sanitizeResponse = (resp: MangaChaptersResponse): MangaChaptersResponse => ({
    ...resp,
    synopsis: sanitizeSynopsis(resp.synopsis) || undefined,
    description: sanitizeSynopsis(resp.description) || undefined,
  });

  // 1. 6h Cache-first lookup (unless user clicked Actualiser)
  if (!params.refresh && canonicalUrl) {
    try {
      const cachedRes = await fetchCachedMangaChapters(canonicalUrl);
      if (params.signal?.aborted) {
        return { ok: false, title: params.seriesName, series_url: canonicalUrl, chapters: [] };
      }
      if (cachedRes.hit && Array.isArray(cachedRes.chapters) && cachedRes.chapters.length > 0) {
        return sanitizeResponse({
          ok: true,
          title: cachedRes.title || params.seriesName,
          series_url: cachedRes.series_url || canonicalUrl,
          synopsis: cachedRes.synopsis,
          description: cachedRes.description,
          chapters: cachedRes.chapters,
          total: cachedRes.total ?? cachedRes.chapters.length,
          cloudflare_blocked: false,
          cached: true,
          cache_source: cachedRes.cache_source || 'extension',
          cached_at: cachedRes.cached_at,
          cache_age_sec: cachedRes.cache_age_sec,
        });
      }
    } catch {
      // Proceed with live fetch if cache endpoint is unreachable
    }
  }

  const runExtensionFetch = async (): Promise<MangaChaptersResponse> => {
    const extRes = await fetchChaptersViaExtension(canonicalUrl, {
      refresh: params.refresh,
      signal: params.signal,
      onStatus: params.onStatus,
      timeoutMs: params.timeoutMs,
    });
    if (extRes.cancelled) {
      return { ok: false, title: params.seriesName, series_url: canonicalUrl, chapters: [] };
    }
    if (extRes.ok && extRes.chapters.length > 0) {
      if (!extRes.cached && canonicalUrl) {
        saveCachedMangaChapters({
          url: canonicalUrl,
          title: extRes.title || params.seriesName,
          chapters: extRes.chapters,
          source: 'extension',
          pages_scanned: extRes.pagesScanned,
        }).catch(() => {});
      }
      return {
        ok: true,
        title: extRes.title || params.seriesName,
        series_url: canonicalUrl,
        chapters: extRes.chapters,
        total: extRes.chapters.length,
        cloudflare_blocked: false,
        cached: true,
        cache_source: 'extension',
        cache_age_sec: 0,
      };
    }
    return {
      ok: false,
      title: extRes.title || params.seriesName,
      series_url: canonicalUrl,
      chapters: [],
      cloudflare_blocked: Boolean(extRes.captchaDetected || extRes.timedOut),
      error: extRes.error,
    };
  };

  // 2. Fast path for known CF hosts when WebtoonSnap is installed
  if (canonicalUrl && canUseExt && isKnownCloudflareUrl(canonicalUrl)) {
    return runExtensionFetch();
  }

  // 3. Backend fetch
  try {
    const data = sanitizeResponse(
      await fetchRemoteSeriesChapters(params.seriesName, canonicalUrl || undefined, {
        refresh: params.refresh,
      })
    );
    if (params.signal?.aborted) {
      return { ok: false, title: params.seriesName, series_url: canonicalUrl, chapters: [] };
    }
    const isCfOrEmpty =
      Boolean(data.cloudflare_blocked) ||
      (data.chapters.length === 0 && Boolean(canonicalUrl));
    if (isCfOrEmpty && canonicalUrl && canUseExt) {
      return runExtensionFetch();
    }
    return data;
  } catch (err) {
    if (params.signal?.aborted) {
      return { ok: false, title: params.seriesName, series_url: canonicalUrl, chapters: [] };
    }
    if (canonicalUrl && canUseExt) {
      return runExtensionFetch();
    }
    if (canonicalUrl && isKnownCloudflareUrl(canonicalUrl)) {
      return {
        ok: false,
        title: params.seriesName,
        series_url: canonicalUrl,
        chapters: [],
        cloudflare_blocked: true,
        error: err instanceof Error ? err.message : undefined,
      };
    }
    throw err;
  }
}
