import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchWithTimeout } from './http';
import { subscribeToPipelineJob } from './pipeline';
import type { PipelineJobEvent, PipelineRequest } from '../types/scanflow';

const DUMMY_REQ: PipelineRequest = {
  folder: 'demo',
  lang: 'auto',
  series: null,
  auto_stitch: true,
  run_ocr: true,
  run_translate: true,
  run_typeset: true,
  stream_pages: true,
};

class MockEventSource {
  static instances: MockEventSource[] = [];
  url: string;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  closed = false;

  constructor(url: string) {
    this.url = url;
    MockEventSource.instances.push(this);
  }

  close() {
    this.closed = true;
  }

  emit(payload: Record<string, unknown>) {
    this.onmessage?.({ data: JSON.stringify(payload) });
  }
}

describe('fetchWithTimeout', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('aborts immediately when external AbortSignal aborts', async () => {
    const external = new AbortController();
    let capturedSignal: AbortSignal | undefined;

    vi.stubGlobal(
      'fetch',
      vi.fn((_url: string, init?: RequestInit) => {
        capturedSignal = init?.signal as AbortSignal | undefined;
        return new Promise<Response>((_resolve, reject) => {
          capturedSignal?.addEventListener('abort', () => {
            reject(new DOMException('Aborted', 'AbortError'));
          });
        });
      })
    );

    const promise = fetchWithTimeout('http://127.0.0.1:8000/api/captures', { signal: external.signal }, 5000);
    external.abort();

    await expect(promise).rejects.toThrow();
    expect(capturedSignal?.aborted).toBe(true);
  });
});

describe('subscribeToPipelineJob', () => {
  afterEach(() => {
    MockEventSource.instances = [];
    vi.unstubAllGlobals();
  });

  it('keeps EventSource open for queued and running, closes on terminal statuses', () => {
    vi.stubGlobal('EventSource', MockEventSource);
    const events: PipelineJobEvent[] = [];
    const onError = vi.fn();

    subscribeToPipelineJob('job1', DUMMY_REQ, (e) => events.push(e), onError);
    const es = MockEventSource.instances[0];
    expect(es).toBeDefined();

    es.emit({ job_id: 'job1', folder: 'demo', status: 'queued', completed_pages: [] });
    expect(es.closed).toBe(false);

    es.emit({ job_id: 'job1', folder: 'demo', status: 'running', completed_pages: [] });
    expect(es.closed).toBe(false);

    es.emit({ job_id: 'job1', folder: 'demo', status: 'done', completed_pages: [] });
    expect(es.closed).toBe(true);
    expect(events).toHaveLength(3);
    expect(onError).not.toHaveBeenCalled();
  });

  it.each(['error', 'cancelled', 'interrupted'])('closes on terminal status %s', (status) => {
    vi.stubGlobal('EventSource', MockEventSource);
    subscribeToPipelineJob('job2', DUMMY_REQ, () => {});
    const es = MockEventSource.instances[0];

    es.emit({ job_id: 'job2', folder: 'demo', status, completed_pages: [] });
    expect(es.closed).toBe(true);
  });

  it('closes cleanly without calling onError after manual unsubscribe', () => {
    vi.stubGlobal('EventSource', MockEventSource);
    const onError = vi.fn();
    const unsub = subscribeToPipelineJob('job3', DUMMY_REQ, () => {}, onError);
    const es = MockEventSource.instances[0];

    unsub();
    expect(es.closed).toBe(true);

    // Subsequent error callback after manual close must be ignored
    es.onerror?.();
    expect(onError).not.toHaveBeenCalled();
  });

  it('stamps ?t= once per completed page index across SSE ticks', () => {
    vi.stubGlobal('EventSource', MockEventSource);
    vi.useFakeTimers();
    try {
      vi.setSystemTime(1000);
      const events: PipelineJobEvent[] = [];
      subscribeToPipelineJob('job4', DUMMY_REQ, (e) => events.push(e));
      const es = MockEventSource.instances[0];

      es.emit({
        job_id: 'job4',
        folder: 'demo',
        status: 'running',
        completed_pages: [{ page_idx: 0, url: '/captures/demo/translated/001.jpg' }],
      });
      const firstStampUrl = events[0].completed_pages[0].url;
      expect(firstStampUrl).toContain('?t=1000');

      vi.setSystemTime(2500);
      es.emit({
        job_id: 'job4',
        folder: 'demo',
        status: 'running',
        completed_pages: [
          { page_idx: 0, url: '/captures/demo/translated/001.jpg' },
          { page_idx: 1, url: '/captures/demo/translated/002.jpg' },
        ],
      });
      expect(events[1].completed_pages[0].url).toBe(firstStampUrl);
      expect(events[1].completed_pages[1].url).toContain('?t=2500');
    } finally {
      vi.useRealTimers();
    }
  });
});
