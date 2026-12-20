import type { CaptureSummary } from '../types/scanflow';
import { extractChapterUrl, importChapterToWorkspace } from '../services/api';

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
  error?: string;
  captchaDetected?: boolean;
}

export interface ExtExtractParams {
  url: string;
  title?: string;
  series?: string;
  chapter?: string;
  lang: string;
  strategy?: 'auto' | 'direct' | 'screenshot';
  outputMode?: 'original' | 'clean' | 'ocr';
  timeoutMs?: number;
  onProgress?: (status: ExtExtractProgress) => void;
}

interface ExtStatusMessageData {
  type?: string;
  requestId?: string;
  status?: {
    running?: boolean;
    requestId?: string;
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
      statusText: 'Ouverture via WebtoonSnap...',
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
          lang: params.lang,
          strategy: params.strategy || 'auto',
          outputMode: params.outputMode || 'original',
          autoSendLocal: true,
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

/**
 * Extracts and imports a chapter via backend `/extract` + `/api/chapters/import`,
 * automatically using/falling back to the WebtoonSnap extension bridge for known
 * Cloudflare hosts or whenever the backend returns `cloudflare_blocked` or 0 images.
 */
export async function extractAndImportChapter(
  params: ExtractAndImportParams
): Promise<ExtractAndImportResult> {
  const canUseExt = params.extensionInstalled || isWebtoonSnapInstalled();

  const runViaExtension = async (): Promise<ExtractAndImportResult> => {
    const extRes = await extractChapterViaExtension({
      url: params.url,
      title: params.title,
      series: params.series,
      chapter: params.chapter,
      lang: params.lang,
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

  if (canUseExt && isKnownCloudflareUrl(params.url)) {
    return runViaExtension();
  }

  params.onProgress?.({
    progress: 15,
    statusText: `Extraction & téléchargement de ${params.title}...`,
    via: 'backend',
  });

  const ext = await extractChapterUrl(params.url);
  if (ext.cloudflare_blocked || ext.images.length === 0) {
    if (canUseExt) {
      params.onProgress?.({
        progress: 20,
        statusText: 'Cloudflare / 0 images — bascule vers WebtoonSnap...',
        via: 'extension',
      });
      return runViaExtension();
    }
    return {
      ok: false,
      blocked: true,
      error: 'Cloudflare ou 0 images trouvées — utilise WebtoonSnap.',
      via: 'backend',
    };
  }

  const imported = await importChapterToWorkspace({
    title: params.title,
    url: params.url,
    lang: params.lang,
    series: params.series,
    chapter: params.chapter,
    cover_url: params.coverUrl || undefined,
    images: ext.images.map((u) => ({ url: u })),
  });

  const capture: CaptureSummary = imported.capture ?? {
    folder: imported.folder,
    title: params.title,
    series: params.series,
    chapter: params.chapter,
    url: params.url,
    lang: params.lang,
    image_count: ext.images.length,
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
    imageCount: ext.images.length,
    via: 'backend',
  };
}
