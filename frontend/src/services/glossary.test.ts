import { afterEach, describe, expect, it, vi } from 'vitest';
import { fetchGlossary } from './glossary';

describe('fetchGlossary', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('throws on HTTP 500 instead of returning empty entries', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify({ detail: 'Server exploded' }), {
          status: 500,
          headers: { 'Content-Type': 'application/json' },
        })
      )
    );

    await expect(fetchGlossary('Solo Leveling')).rejects.toThrow('Server exploded');
  });

  it('throws on HTTP 404 instead of returning empty entries', async () => {
    vi.stubGlobal(
      'fetch',
      vi.fn(async () => new Response('Not found', { status: 404 }))
    );

    await expect(fetchGlossary('Unknown Series')).rejects.toThrow('Failed loading glossary (404)');
  });

  it('returns parsed glossary payload on HTTP 200', async () => {
    const payload = { series: 'Solo Leveling', entries: { Jinwoo: 'جينوو' } };
    vi.stubGlobal(
      'fetch',
      vi.fn(async () =>
        new Response(JSON.stringify(payload), {
          status: 200,
          headers: { 'Content-Type': 'application/json' },
        })
      )
    );

    await expect(fetchGlossary('Solo Leveling')).resolves.toEqual(payload);
  });
});
