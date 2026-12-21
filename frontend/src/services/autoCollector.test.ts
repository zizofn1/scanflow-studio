import { afterEach, describe, expect, it, vi } from 'vitest';
import { extractAutoCollectorChapterImages } from './autoCollector';

describe('extractAutoCollectorChapterImages', () => {
  afterEach(() => {
    vi.unstubAllGlobals();
  });

  it('preserves daily_limit flag and reason when /extract returns 0 images', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: false,
            title: 'Martial Peak Ch.1',
            images: [],
            dom_images: [],
            intercepted_images: [],
            cloudflare_blocked: false,
            daily_limit: true,
            reason: 'daily_limit',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      )
    );

    const res = await extractAutoCollectorChapterImages(
      'https://mihumh.com/comic/836572100972549/chapter/836572101197829'
    );
    expect(res.urls).toEqual([]);
    expect(res.daily_limit).toBe(true);
    expect(res.reason).toBe('daily_limit');
    expect(res.app_exclusive).toBeUndefined();
  });

  it('preserves app_exclusive flag and reason when /extract returns 0 images', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: false,
            title: 'Locked Chapter',
            images: [],
            dom_images: [],
            intercepted_images: [],
            cloudflare_blocked: false,
            app_exclusive: true,
            reason: 'app_exclusive',
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      )
    );

    const res = await extractAutoCollectorChapterImages(
      'https://mihumh.com/comic/836572100972549/chapter/999999'
    );
    expect(res.urls).toEqual([]);
    expect(res.app_exclusive).toBe(true);
    expect(res.reason).toBe('app_exclusive');
    expect(res.daily_limit).toBeUndefined();
  });

  it('still throws on cloudflare_blocked and deduplicates URLs on normal responses', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: false,
            cloudflare_blocked: true,
            images: [],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      )
    );

    await expect(
      extractAutoCollectorChapterImages('https://example.com/ch1')
    ).rejects.toThrow('Cloudflare detected');

    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(
          JSON.stringify({
            ok: true,
            title: 'Demo Ch.1',
            images: ['https://cdn.example.com/1.webp', 'https://cdn.example.com/1.webp', 'https://cdn.example.com/2.webp'],
          }),
          { status: 200, headers: { 'Content-Type': 'application/json' } }
        )
      )
    );

    const okRes = await extractAutoCollectorChapterImages('https://example.com/ch1');
    expect(okRes.urls).toEqual([
      'https://cdn.example.com/1.webp',
      'https://cdn.example.com/2.webp',
    ]);
    expect(okRes.reason).toBeUndefined();
    expect(okRes.daily_limit).toBeUndefined();
    expect(okRes.app_exclusive).toBeUndefined();
  });
});
