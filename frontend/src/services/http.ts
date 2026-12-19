function resolveApiBase(): string {
  const envBase = import.meta.env?.VITE_API_BASE;
  if (envBase) return envBase;
  if (typeof window === 'undefined') return 'http://127.0.0.1:8000';
  if (window.location.port === '8000') return '';
  return `${window.location.protocol}//${window.location.hostname}:8000`;
}

export const API_BASE = resolveApiBase();

export function resolveBackendUrl(url?: string): string {
  if (!url) return '';
  if (
    url.startsWith('http://') ||
    url.startsWith('https://') ||
    url.startsWith('data:') ||
    url.startsWith('blob:')
  ) {
    return url;
  }
  if (url.startsWith('/src/assets/')) {
    return url;
  }
  return `${API_BASE}${url.startsWith('/') ? '' : '/'}${url}`;
}

export async function fetchWithTimeout(
  url: string,
  init: RequestInit = {},
  timeoutMs = 2400
): Promise<Response> {
  const controller = new AbortController();
  const externalSignal = init.signal;
  const onExternalAbort = () => controller.abort();

  if (externalSignal) {
    if (externalSignal.aborted) {
      controller.abort();
    } else {
      externalSignal.addEventListener('abort', onExternalAbort, { once: true });
    }
  }

  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...init, signal: controller.signal });
  } finally {
    clearTimeout(timer);
    if (externalSignal) {
      externalSignal.removeEventListener('abort', onExternalAbort);
    }
  }
}

export async function apiRequest(
  path: string,
  init: RequestInit = {},
  timeoutMs?: number
): Promise<Response> {
  const url = `${API_BASE}${path}`;
  return timeoutMs !== undefined ? fetchWithTimeout(url, init, timeoutMs) : fetch(url, init);
}

export function jsonInit(
  method: 'POST' | 'PUT' | 'DELETE' | 'PATCH',
  body?: unknown
): RequestInit {
  return {
    method,
    headers: { 'Content-Type': 'application/json' },
    ...(body !== undefined ? { body: JSON.stringify(body) } : {}),
  };
}

export async function readJsonDetailError(
  res: Response,
  fallbackMessage: string
): Promise<Error> {
  const err = await res.json().catch(() => ({}));
  return new Error(err.detail || fallbackMessage);
}

export async function readTextError(
  res: Response,
  fallbackMessage: string
): Promise<Error> {
  const txt = await res.text().catch(() => '');
  return new Error(txt || fallbackMessage);
}
