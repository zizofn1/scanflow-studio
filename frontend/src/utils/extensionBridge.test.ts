import { test, afterEach } from 'vitest';
import assert from 'node:assert/strict';
import {
  extractAndImportChapter,
  extractChapterViaExtension,
  isKnownCloudflareUrl,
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
    lang: 'en',
    onProgress: (st) => progressSeen.push(st.progress),
  });

  assert.equal(res.ok, true);
  assert.equal(res.folder, 'Demo_Ch1_2026-12-20');
  assert.equal(res.totalSaved, 10);
  assert.equal(receivedPayload?.series, 'Demo');
  assert.equal(receivedPayload?.chapter, '1');
  assert.equal(receivedPayload?.title, 'Demo — Ch.1');
  assert.equal(receivedPayload?.autoSendLocal, true);
  assert.ok(progressSeen.includes(50));
});

test('extractAndImportChapter falls back to WebtoonSnap when backend returns cloudflare_blocked', async () => {
  let extCalled = false;
  installMockWindow((data, emit) => {
    if (data.type === 'SCANFLOW_EXT_EXTRACT') {
      extCalled = true;
      const reqId = String((data.payload as Record<string, unknown>)?.requestId || '');
      queueMicrotask(() => {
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
      });
    }
  });

  globalThis.fetch = (async () =>
    new Response(
      JSON.stringify({ ok: true, title: 'Ch.2', images: [], cloudflare_blocked: true }),
      { status: 200, headers: { 'Content-Type': 'application/json' } }
    )) as typeof fetch;

  const res = await extractAndImportChapter({
    url: 'https://unknown-cf.example/chapter-2',
    title: 'Series — Ch.2',
    series: 'Series',
    chapter: '2',
    lang: 'en',
    extensionInstalled: true,
  });

  assert.equal(extCalled, true);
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
