import { test, afterEach } from 'vitest';
import assert from 'node:assert/strict';
import {
  deriveCanonicalSeriesUrl,
  extractAndImportChapter,
  extractChapterViaExtension,
  fetchChaptersViaExtension,
  fetchRemoteChaptersWithFallback,
  isKnownCloudflareUrl,
  sanitizeSynopsis,
} from './extensionBridge';

const origWindow = (globalThis as { window?: unknown }).window;
const origDocument = (globalThis as { document?: unknown }).document;
const origFetch = globalThis.fetch;

afterEach(() => {
  if (origWindow === undefined) {
    delete (globalThis as { window?: unknown }).window;
  } else {
    (globalThis as { window?: unknown }).window = origWindow;
  }
  if (origDocument === undefined) {
    delete (globalThis as { document?: unknown }).document;
  } else {
    (globalThis as { document?: unknown }).document = origDocument;
  }
  globalThis.fetch = origFetch;
});

function installMockWindow(
  onPostMessage: (data: Record<string, unknown>, emit: (msg: Record<string, unknown>) => void) => void
) {
  const listeners = new Set<(event: MessageEvent) => void>();
  const mockWin = {
    addEventListener(type: string, fn: (event: MessageEvent) => void) {
      if (type === 'message') listeners.add(fn);
    },
    removeEventListener(type: string, fn: (event: MessageEvent) => void) {
      if (type === 'message') listeners.delete(fn);
    },
    postMessage(data: Record<string, unknown>) {
      const emit = (msg: Record<string, unknown>) => {
        for (const fn of Array.from(listeners)) {
          fn({ source: mockWin, data: msg } as unknown as MessageEvent);
        }
      };
      onPostMessage(data, emit);
    },
  };
  (globalThis as { window?: unknown }).window = mockWin;
  (globalThis as { document?: unknown }).document = {
    documentElement: { dataset: { webtoonsnapInstalled: '2.1' } },
  };
  return mockWin;
}

test('isKnownCloudflareUrl matches comix.li, asurascans.com, arabshentai.com and subdomains', () => {
  assert.equal(isKnownCloudflareUrl('https://comix.li/title/abc/1-chapter-1'), true);
  assert.equal(isKnownCloudflareUrl('https://www.asurascans.com/ch-1'), true);
  assert.equal(isKnownCloudflareUrl('https://arabshentai.com/manga/x/1'), true);
  assert.equal(isKnownCloudflareUrl('https://www.webtoons.com/en/action/demo/ep-1/viewer'), false);
  assert.equal(isKnownCloudflareUrl(''), false);
});

test('extractChapterViaExtension forwards metadata and resolves folder on completion', async () => {
  let receivedPayload: Record<string, unknown> | undefined;
  const progressSeen: number[] = [];

  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_EXTRACT') {
      receivedPayload = data.payload as Record<string, unknown>;
      const reqId = String(receivedPayload?.requestId || '');
      queueMicrotask(() => {
        emit({
          type: 'SCANFLOW_EXT_STATUS',
          requestId: reqId,
          status: { running: true, requestId: reqId, progress: 50, statusText: 'Direct: 5/10 images' },
        });
        emit({
          type: 'SCANFLOW_EXT_STATUS',
          requestId: reqId,
          status: {
            running: false,
            requestId: reqId,
            progress: 100,
            totalSaved: 10,
            folder: 'Demo_Ch1_2026-12-20',
            statusText: 'Done!',
          },
        });
      });
    }
  });

  const res = await extractChapterViaExtension({
    url: 'https://comix.li/title/abc/1-chapter-1',
    title: 'Demo — Ch.1',
    series: 'Demo',
    chapter: '1',
    coverUrl: 'http://127.0.0.1:8000/proxy-img?url=https%3A%2F%2Fcdn.example%2Fposter.jpg',
    lang: 'en',
    onProgress: (st) => progressSeen.push(st.progress),
  });

  assert.equal(res.ok, true);
  assert.equal(res.folder, 'Demo_Ch1_2026-12-20');
  assert.equal(res.totalSaved, 10);
  assert.equal(receivedPayload?.series, 'Demo');
  assert.equal(receivedPayload?.chapter, '1');
  assert.equal(receivedPayload?.title, 'Demo — Ch.1');
  assert.equal(
    receivedPayload?.coverUrl,
    'http://127.0.0.1:8000/proxy-img?url=https%3A%2F%2Fcdn.example%2Fposter.jpg'
  );
  assert.equal(
    receivedPayload?.cover_url,
    'http://127.0.0.1:8000/proxy-img?url=https%3A%2F%2Fcdn.example%2Fposter.jpg'
  );
  assert.equal(receivedPayload?.autoSendLocal, true);
  assert.ok(progressSeen.includes(50));
});

test('extractAndImportChapter Path 1: tries backend first even for KNOWN_CF_HOSTS', async () => {
  let extCalled = false;
  let importedBody: Record<string, unknown> | undefined;

  installMockWindow(() => {
    extCalled = true;
  });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.includes('/extract')) {
      return new Response(
        JSON.stringify({
          ok: true,
          title: 'Comix Ch.1',
          images: ['https://cdn.example/1.jpg', 'https://cdn.example/2.jpg'],
          cloudflare_blocked: false,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    if (u.includes('/api/chapters/import')) {
      importedBody = JSON.parse(String(init?.body || '{}'));
      return new Response(
        JSON.stringify({
          ok: true,
          folder: 'Comix_Ch1',
          saved_count: 2,
          capture: {
            folder: 'Comix_Ch1',
            title: 'Comix — Ch.1',
            series: 'Comix',
            chapter: '1',
            url: 'https://comix.li/title/abc/1-chapter-1',
            lang: 'en',
            image_count: 2,
            has_prepared: false,
            has_ocr: false,
            has_translation: false,
            has_typeset: false,
            in_dataset: false,
          },
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  }) as typeof fetch;

  const res = await extractAndImportChapter({
    url: 'https://comix.li/title/abc/1-chapter-1',
    title: 'Comix — Ch.1',
    series: 'Comix',
    chapter: '1',
    lang: 'en',
    extensionInstalled: true,
  });

  assert.equal(extCalled, false);
  assert.equal(res.ok, true);
  if (res.ok) {
    assert.equal(res.via, 'backend');
    assert.equal(res.folder, 'Comix_Ch1');
    assert.equal(res.imageCount, 2);
  }
  assert.equal(importedBody?.referer, 'https://comix.li/title/abc/1-chapter-1');
  assert.equal(Array.isArray(importedBody?.images), true);
  assert.equal((importedBody?.images as unknown[]).length, 2);
});

test('extractAndImportChapter Path 2: Hybrid mode extracts URLs only via extension then downloads via Python', async () => {
  const extPayloads: Array<Record<string, unknown>> = [];
  const statuses: string[] = [];
  let importedBody: Record<string, unknown> | undefined;

  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_EXTRACT') {
      const payload = data.payload as Record<string, unknown>;
      extPayloads.push(payload);
      const reqId = String(payload?.requestId || '');
      queueMicrotask(() => {
        emit({
          type: 'SCANFLOW_EXT_STATUS',
          requestId: reqId,
          status: {
            running: false,
            requestId: reqId,
            urlsOnly: true,
            totalSaved: 2,
            images: ['https://img.cdn/page1.webp', 'https://img.cdn/page2.webp'],
            referer: 'https://comix.li/title/abc/2-chapter-2',
          },
        });
      });
    }
  });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.includes('/extract')) {
      return new Response(
        JSON.stringify({ ok: true, title: 'Ch.2', images: [], cloudflare_blocked: true }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    if (u.includes('/api/chapters/import')) {
      importedBody = JSON.parse(String(init?.body || '{}'));
      return new Response(
        JSON.stringify({
          ok: true,
          folder: 'Hybrid_Ch2',
          saved_count: 2,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  }) as typeof fetch;

  const res = await extractAndImportChapter({
    url: 'https://comix.li/title/abc/2-chapter-2',
    title: 'Series — Ch.2',
    series: 'Series',
    chapter: '2',
    lang: 'en',
    extensionInstalled: true,
    onProgress: (st) => statuses.push(st.statusText),
  });

  assert.equal(extPayloads.length, 1);
  assert.equal(extPayloads[0]?.urlsOnly, true);
  assert.equal(extPayloads[0]?.autoSendLocal, false);
  assert.equal(importedBody?.referer, 'https://comix.li/title/abc/2-chapter-2');
  assert.deepEqual(importedBody?.images, [
    { url: 'https://img.cdn/page1.webp' },
    { url: 'https://img.cdn/page2.webp' },
  ]);
  assert.ok(statuses.some((s) => s.includes('Extraction des URLs via WebtoonSnap')));
  assert.ok(statuses.some((s) => s.includes('Téléchargement rapide via serveur Python')));
  assert.equal(res.ok, true);
  if (res.ok) {
    assert.equal(res.via, 'backend');
    assert.equal(res.folder, 'Hybrid_Ch2');
    assert.equal(res.imageCount, 2);
  }
});

test('extractAndImportChapter Path 3: falls back to full extension blob capture when CDN blocks Python', async () => {
  const extPayloads: Array<Record<string, unknown>> = [];

  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_EXTRACT') {
      const payload = data.payload as Record<string, unknown>;
      extPayloads.push(payload);
      const reqId = String(payload?.requestId || '');
      queueMicrotask(() => {
        if (payload?.urlsOnly) {
          emit({
            type: 'SCANFLOW_EXT_STATUS',
            requestId: reqId,
            status: {
              running: false,
              requestId: reqId,
              urlsOnly: true,
              totalSaved: 2,
              images: ['https://blocked.cdn/1.jpg', 'https://blocked.cdn/2.jpg'],
              referer: 'https://unknown-cf.example/chapter-2',
            },
          });
        } else {
          emit({
            type: 'SCANFLOW_EXT_STATUS',
            requestId: reqId,
            status: {
              running: false,
              requestId: reqId,
              totalSaved: 4,
              folder: 'CF_Site_Ch2',
            },
          });
        }
      });
    }
  });

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    if (u.includes('/extract')) {
      return new Response(
        JSON.stringify({ ok: true, title: 'Ch.2', images: [], cloudflare_blocked: true }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    if (u.includes('/api/chapters/import')) {
      return new Response(
        JSON.stringify({ detail: 'CDN_BLOCKED: Failed to download/decode images (0/2 saved)' }),
        {
          status: 502,
          headers: {
            'Content-Type': 'application/json',
            'X-Import-Error-Code': 'cdn_blocked',
          },
        }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  }) as typeof fetch;

  const res = await extractAndImportChapter({
    url: 'https://unknown-cf.example/chapter-2',
    title: 'Series — Ch.2',
    series: 'Series',
    chapter: '2',
    lang: 'en',
    extensionInstalled: true,
  });

  assert.equal(extPayloads.length, 2);
  assert.equal(extPayloads[0]?.urlsOnly, true);
  assert.equal(extPayloads[0]?.autoSendLocal, false);
  assert.equal(extPayloads[1]?.urlsOnly, false);
  assert.equal(extPayloads[1]?.autoSendLocal, true);
  assert.equal(res.ok, true);
  if (res.ok) {
    assert.equal(res.via, 'extension');
    assert.equal(res.folder, 'CF_Site_Ch2');
    assert.equal(res.imageCount, 4);
  }
});

test('extractAndImportChapter returns clear blocked error when WebtoonSnap is not installed', async () => {
  (globalThis as { document?: unknown }).document = {
    documentElement: { dataset: {} },
  };
  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({ ok: false, title: '', images: [], cloudflare_blocked: true }),
      { status: 200, headers: { 'Content-Type': 'application/json' } }
    )) as typeof fetch;

  const res = await extractAndImportChapter({
    url: 'https://comix.li/title/abc/1-chapter-1',
    title: 'Series — Ch.1',
    series: 'Series',
    chapter: '1',
    lang: 'en',
    extensionInstalled: false,
  });

  assert.equal(res.ok, false);
  if (!res.ok) {
    assert.equal(res.blocked, true);
    assert.equal(res.error, 'Cloudflare ou 0 images trouvées — utilise WebtoonSnap.');
  }
});

test('deriveCanonicalSeriesUrl normalizes comix.li chapter URLs and other site patterns', () => {
  assert.equal(
    deriveCanonicalSeriesUrl('https://comix.li/title/6wqz-king-of-the-octagon/12345-chapter-86'),
    'https://comix.li/title/6wqz-king-of-the-octagon'
  );
  assert.equal(
    deriveCanonicalSeriesUrl('https://comix.li/title/6wqz-king-of-the-octagon/'),
    'https://comix.li/title/6wqz-king-of-the-octagon'
  );
  assert.equal(
    deriveCanonicalSeriesUrl('https://example.org/series/my-manhwa/chapter-12'),
    'https://example.org/series/my-manhwa'
  );
  assert.equal(
    deriveCanonicalSeriesUrl('https://www.webtoons.com/en/action/demo/ep-3/viewer?title_no=99&episode_no=3'),
    'https://www.webtoons.com/en/action/demo/list?title_no=99'
  );
});

test('sanitizeSynopsis rejects generic Comix SEO boilerplate in EN and AR', () => {
  assert.equal(sanitizeSynopsis('Comix is the best site to read manga online for free.'), '');
  assert.equal(sanitizeSynopsis('أفضل موقع لقراءة مانغا'), '');
  assert.equal(
    sanitizeSynopsis('A veteran fighter enters a brutal tournament to save his gym.'),
    'A veteran fighter enters a brutal tournament to save his gym.'
  );
});

test('fetchChaptersViaExtension emits status updates, resolves chapters, and handles cancellation', async () => {
  const statuses: string[] = [];
  let cancelSent = false;

  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_FETCH_CHAPTERS') {
      const reqId = String((data.payload as Record<string, unknown>)?.requestId || '');
      queueMicrotask(() => {
        emit({
          type: 'SCANFLOW_EXT_CHAPTERS_STATUS',
          requestId: reqId,
          phase: 'paginating',
          message: 'comix.li — page 2/4...',
        });
        emit({
          type: 'SCANFLOW_EXT_CHAPTERS_RESULT',
          requestId: reqId,
          ok: true,
          title: 'King of the Octagon',
          chapters: [{ url: 'https://comix.li/title/6wqz/1-chapter-1', title: 'Ch.1', chapter: '1' }],
          cached: true,
          pagesScanned: 4,
        });
      });
    } else if (data.type === 'SCANFLOW_EXT_CANCEL_FETCH_CHAPTERS') {
      cancelSent = true;
    }
  });

  const res = await fetchChaptersViaExtension('https://comix.li/title/6wqz', {
    onStatus: (st) => statuses.push(st.message),
  });
  assert.equal(res.ok, true);
  assert.equal(res.chapters.length, 1);
  assert.equal(res.pagesScanned, 4);
  assert.ok(statuses.includes('comix.li — page 2/4...'));

  const ac = new AbortController();
  installMockWindow((data) => {
    if (data.type === 'SCANFLOW_EXT_CANCEL_FETCH_CHAPTERS') {
      cancelSent = true;
    }
  });
  const pending = fetchChaptersViaExtension('https://comix.li/title/6wqz', {
    signal: ac.signal,
  });
  ac.abort();
  const cancelledRes = await pending;
  assert.equal(cancelledRes.cancelled, true);
  assert.equal(cancelSent, true);
});

test('fetchRemoteChaptersWithFallback hits 6h cache using canonical URL from chapter URL', async () => {
  const seenUrls: string[] = [];
  installMockWindow(() => {
    throw new Error('Extension should not be invoked on cache hit');
  });

  globalThis.fetch = (async (input: RequestInfo | URL) => {
    const u = String(input);
    seenUrls.push(u);
    if (u.includes('/api/manga/chapters/cache')) {
      return new Response(
        JSON.stringify({
          ok: true,
          hit: true,
          title: 'King of the Octagon',
          series_url: 'https://comix.li/title/6wqz-king-of-the-octagon',
          synopsis: 'Comix is the best site to read manga online for free.',
          chapters: [{ url: 'https://comix.li/title/6wqz-king-of-the-octagon/1-chapter-86', title: 'Ch.86', chapter: '86' }],
          cache_source: 'extension',
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  }) as typeof fetch;

  const res = await fetchRemoteChaptersWithFallback({
    seriesName: 'King of the Octagon',
    rawUrl: 'https://comix.li/title/6wqz-king-of-the-octagon/12345-chapter-86',
    extensionInstalled: true,
  });

  assert.equal(res.ok, true);
  assert.equal(res.cached, true);
  assert.equal(res.chapters.length, 1);
  assert.equal(res.synopsis, undefined);
  assert.ok(seenUrls[0].includes(encodeURIComponent('https://comix.li/title/6wqz-king-of-the-octagon')));
});

test('fetchRemoteChaptersWithFallback falls back to WebtoonSnap when backend returns CF or 0 chapters', async () => {
  let extCalled = false;
  let cacheSaved = false;

  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_FETCH_CHAPTERS') {
      extCalled = true;
      const reqId = String((data.payload as Record<string, unknown>)?.requestId || '');
      queueMicrotask(() => {
        emit({
          type: 'SCANFLOW_EXT_CHAPTERS_RESULT',
          requestId: reqId,
          ok: true,
          title: 'Protected Series',
          chapters: [{ url: 'https://cf-unknown.example/series/demo/ch-1', title: 'Ch.1', chapter: '1' }],
          cached: false,
          pagesScanned: 1,
        });
      });
    }
  });

  globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
    const u = String(input);
    if (u.includes('/api/manga/chapters/cache') && (!init || !init.method || init.method === 'GET')) {
      return new Response(JSON.stringify({ ok: true, hit: false, chapters: [] }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (u.includes('/api/manga/chapters/cache') && init?.method === 'POST') {
      cacheSaved = true;
      return new Response(JSON.stringify({ ok: true, cached: true }), {
        status: 200,
        headers: { 'Content-Type': 'application/json' },
      });
    }
    if (u.includes('/api/series/remote-chapters')) {
      return new Response(
        JSON.stringify({
          ok: false,
          title: 'Protected Series',
          series_url: 'https://cf-unknown.example/series/demo',
          chapters: [],
          cloudflare_blocked: true,
        }),
        { status: 200, headers: { 'Content-Type': 'application/json' } }
      );
    }
    throw new Error(`Unexpected fetch: ${u}`);
  }) as typeof fetch;

  const res = await fetchRemoteChaptersWithFallback({
    seriesName: 'Protected Series',
    rawUrl: 'https://cf-unknown.example/series/demo/chapter-1',
    extensionInstalled: true,
  });

  assert.equal(extCalled, true);
  assert.equal(res.ok, true);
  assert.equal(res.chapters.length, 1);
  assert.equal(cacheSaved, true);
});
